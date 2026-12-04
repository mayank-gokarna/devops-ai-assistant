"""AWS integration (read-only) using boto3.

Credentials, in order of precedence:
  1. Access key ID + secret access key stored (encrypted) on the connection.
  2. A named profile from the server user's ~/.aws config (e.g. after ``aws sso login``).
  3. The default credential chain (environment variables, EC2/ECS/EKS role).
Optionally a role is assumed on top (``role_arn`` / ``external_id``) - the recommended setup is a
dedicated role with the AWS managed ``ReadOnlyAccess`` policy.

Read-only is enforced twice: this class only exposes Describe/List/Get-style calls, and every boto3
client gets a hook that rejects any operation outside an allow-list of read verbs (and a deny-list of
reads that return secrets).
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any

from ..config import get_settings
from ..logging_config import get_logger
from .base import BaseIntegration, ConnectionConfig, IntegrationError, ca_bundle_file

log = get_logger(__name__)

_READ_PREFIXES = ("Describe", "List", "Get", "Lookup", "Filter", "BatchGet", "Search")
# Reads that return secret material - never allowed even though they look read-only.
_DENY_OPS = {"GetSecretValue", "BatchGetSecretValue", "GetParameter", "GetParameters", "GetParametersByPath",
             "GetPasswordData", "GetAuthorizationToken", "GetLoginProfile", "GetCredentialReport",
             "GetSessionToken", "GetFederationToken", "Decrypt", "GetObject"}


def _guard(model=None, **_kw):
    name = getattr(model, "name", "")
    if name in _DENY_OPS or not name.startswith(_READ_PREFIXES):
        raise IntegrationError(f"AWS operation '{name}' blocked: this integration is read-only")


def _iso(v: Any) -> Any:
    return v.isoformat() if isinstance(v, datetime) else v


class AWSIntegration(BaseIntegration):
    kind = "aws"
    display_name = "AWS"

    def __init__(self, cfg: ConnectionConfig):  # no HTTP client - boto3 handles transport
        self.cfg = cfg
        self._session = None
        self._clients: dict[tuple[str, str], Any] = {}
        self.region = (cfg.options.get("region") or "").strip() or "us-east-1"

    async def aclose(self) -> None:
        for c in self._clients.values():
            try:
                c.close()
            except Exception:  # noqa: BLE001
                pass
        self._clients.clear()

    # --- session / clients ------------------------------------------------------------------
    def _verify(self):
        if not self.cfg.verify_ssl:
            return False
        # DEVOPS_CA_BUNDLE, or (Windows) Python CAs + the Windows certificate store; None = botocore default.
        return ca_bundle_file()

    def _botocore_config(self):
        from botocore.config import Config

        return Config(retries={"max_attempts": 3, "mode": "standard"}, connect_timeout=10, read_timeout=30,
                      user_agent_extra="devops-ai-assistant-readonly")

    def _get_session(self):
        if self._session is not None:
            return self._session
        import boto3

        opts = self.cfg.options
        if self.cfg.username and self.cfg.secret:
            session = boto3.Session(aws_access_key_id=self.cfg.username, aws_secret_access_key=self.cfg.secret,
                                    region_name=self.region)
        elif (opts.get("profile") or "").strip():
            session = boto3.Session(profile_name=opts["profile"].strip(), region_name=self.region)
        else:
            session = boto3.Session(region_name=self.region)
        role = (opts.get("role_arn") or "").strip()
        if role:
            sts = session.client("sts", config=self._botocore_config(), verify=self._verify())
            kw: dict[str, Any] = {"RoleArn": role, "RoleSessionName": "devops-ai-readonly", "DurationSeconds": 3600}
            if (opts.get("external_id") or "").strip():
                kw["ExternalId"] = opts["external_id"].strip()
            creds = sts.assume_role(**kw)["Credentials"]  # the only non-read call: obtaining the read-only role
            session = boto3.Session(aws_access_key_id=creds["AccessKeyId"], aws_secret_access_key=creds["SecretAccessKey"],
                                    aws_session_token=creds["SessionToken"], region_name=self.region)
        self._session = session
        return session

    def _client(self, service: str, region: str | None = None):
        key = (service, region or self.region)
        if key not in self._clients:
            client = self._get_session().client(service, region_name=key[1], config=self._botocore_config(),
                                                verify=self._verify())
            client.meta.events.register("before-parameter-build.*.*", _guard)
            self._clients[key] = client
        return self._clients[key]

    async def _call(self, service: str, op: str, region: str | None = None, **params) -> dict[str, Any]:
        from botocore import exceptions as bx

        def run():
            return getattr(self._client(service, region), op)(**params)

        try:
            return await asyncio.to_thread(run)
        except IntegrationError:
            raise
        except bx.ClientError as exc:
            err = exc.response.get("Error", {})
            code = err.get("Code", "Error")
            if code in ("AccessDenied", "AccessDeniedException", "UnauthorizedOperation", "AuthorizationError"):
                raise IntegrationError(f"AWS '{self.cfg.name}': access denied for {service}:{op} - the identity needs "
                                       "read permission for it (e.g. the ReadOnlyAccess managed policy).", 403) from exc
            raise IntegrationError(f"AWS '{self.cfg.name}': {service}:{op} failed: {code}: {err.get('Message', '')}") from exc
        except bx.NoCredentialsError as exc:
            raise IntegrationError(f"AWS '{self.cfg.name}': no credentials found - enter an access key, a profile "
                                   "name, or run on a host with an IAM role.") from exc
        except bx.ProfileNotFound as exc:
            raise IntegrationError(f"AWS '{self.cfg.name}': profile not found: {exc}") from exc
        except (bx.SSOTokenLoadError, bx.UnauthorizedSSOTokenError, bx.TokenRetrievalError) as exc:
            raise IntegrationError(f"AWS '{self.cfg.name}': SSO session expired - run 'aws sso login "
                                   f"--profile {self.cfg.options.get('profile', '')}' on the server.") from exc
        except bx.SSLError as exc:
            raise IntegrationError(f"AWS '{self.cfg.name}': TLS error: {exc}. Set DEVOPS_CA_BUNDLE to your company CA.") from exc
        except (bx.EndpointConnectionError, bx.ConnectTimeoutError, bx.ReadTimeoutError) as exc:
            raise IntegrationError(f"AWS '{self.cfg.name}': cannot reach AWS endpoint: {exc}") from exc
        except bx.BotoCoreError as exc:
            raise IntegrationError(f"AWS '{self.cfg.name}': {type(exc).__name__}: {exc}") from exc

    # --- identity -------------------------------------------------------------------------------
    async def whoami(self) -> dict[str, Any]:
        r = await self._call("sts", "get_caller_identity")
        return {"account": r["Account"], "arn": r["Arn"], "region": self.region}

    async def test_connection(self) -> str:
        me = await self.whoami()
        return f"Connected to AWS account {me['account']} as {me['arn']} (region {me['region']})"

    # --- ECR ------------------------------------------------------------------------------------
    async def ecr_repositories(self, limit: int = 100) -> list[dict[str, Any]]:
        r = await self._call("ecr", "describe_repositories", maxResults=min(limit, 1000))
        return [{"name": x["repositoryName"], "uri": x["repositoryUri"], "created": _iso(x.get("createdAt")),
                 "scan_on_push": (x.get("imageScanningConfiguration") or {}).get("scanOnPush"),
                 "tag_mutability": x.get("imageTagMutability")} for x in r.get("repositories", [])]

    async def ecr_images(self, repository: str, tag: str | None = None, limit: int = 20) -> dict[str, Any]:
        if tag:
            try:
                r = await self._call("ecr", "describe_images", repositoryName=repository, imageIds=[{"imageTag": tag}])
            except IntegrationError as exc:
                if "ImageNotFoundException" in str(exc):
                    return {"repository": repository, "tag": tag, "found": False}
                raise
        else:
            r = await self._call("ecr", "describe_images", repositoryName=repository, maxResults=1000)
        imgs = sorted(r.get("imageDetails", []), key=lambda i: i.get("imagePushedAt") or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
        out = [{"tags": i.get("imageTags", []), "digest": i.get("imageDigest"), "pushed_at": _iso(i.get("imagePushedAt")),
                "size_mb": round((i.get("imageSizeInBytes") or 0) / 1e6, 1),
                "scan_status": (i.get("imageScanStatus") or {}).get("status"),
                "findings": (i.get("imageScanFindingsSummary") or {}).get("findingSeverityCounts")} for i in imgs[:limit]]
        return {"repository": repository, "tag": tag, "found": bool(out), "images": out}

    # --- EKS ------------------------------------------------------------------------------------
    async def eks_clusters(self) -> list[dict[str, Any]]:
        names = (await self._call("eks", "list_clusters")).get("clusters", [])
        out = []
        for n in names[:25]:
            c = (await self._call("eks", "describe_cluster", name=n))["cluster"]
            out.append({"name": n, "status": c.get("status"), "version": c.get("version"),
                        "platform_version": c.get("platformVersion"), "created": _iso(c.get("createdAt")),
                        "health_issues": [i.get("message") for i in (c.get("health") or {}).get("issues", [])]})
        return out

    async def eks_nodegroups(self, cluster: str) -> list[dict[str, Any]]:
        names = (await self._call("eks", "list_nodegroups", clusterName=cluster)).get("nodegroups", [])
        out = []
        for n in names[:25]:
            g = (await self._call("eks", "describe_nodegroup", clusterName=cluster, nodegroupName=n))["nodegroup"]
            out.append({"name": n, "status": g.get("status"), "version": g.get("version"),
                        "instance_types": g.get("instanceTypes"), "scaling": g.get("scalingConfig"),
                        "health_issues": [f"{i.get('code')}: {i.get('message')}" for i in (g.get("health") or {}).get("issues", [])]})
        return out

    # --- CloudWatch -----------------------------------------------------------------------------
    async def alarms(self, state: str = "ALARM", prefix: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        kw: dict[str, Any] = {"MaxRecords": min(limit, 100)}
        if state and state != "ANY":
            kw["StateValue"] = state
        if prefix:
            kw["AlarmNamePrefix"] = prefix
        r = await self._call("cloudwatch", "describe_alarms", **kw)
        return [{"name": a["AlarmName"], "state": a["StateValue"], "reason": (a.get("StateReason") or "")[:300],
                 "since": _iso(a.get("StateUpdatedTimestamp")), "metric": a.get("MetricName"),
                 "namespace": a.get("Namespace"), "dimensions": {d["Name"]: d["Value"] for d in a.get("Dimensions", [])}}
                for a in r.get("MetricAlarms", []) + r.get("CompositeAlarms", [])]

    async def log_groups(self, prefix: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        kw: dict[str, Any] = {"limit": min(limit, 50)}
        if prefix:
            kw["logGroupNamePrefix"] = prefix
        r = await self._call("logs", "describe_log_groups", **kw)
        return [{"name": g["logGroupName"], "retention_days": g.get("retentionInDays"),
                 "stored_mb": round((g.get("storedBytes") or 0) / 1e6, 1)} for g in r.get("logGroups", [])]

    async def search_logs(self, log_group: str, pattern: str | None = None, minutes: int = 60,
                          limit: int = 100) -> dict[str, Any]:
        start = int((datetime.now(timezone.utc) - timedelta(minutes=minutes)).timestamp() * 1000)
        kw: dict[str, Any] = {"logGroupName": log_group, "startTime": start, "limit": min(limit, 500)}
        if pattern:
            kw["filterPattern"] = pattern
        r = await self._call("logs", "filter_log_events", **kw)
        events = [{"time": datetime.fromtimestamp(e["timestamp"] / 1000, tz=timezone.utc).isoformat(),
                   "stream": e.get("logStreamName"), "message": (e.get("message") or "")[:1000]} for e in r.get("events", [])]
        return {"log_group": log_group, "pattern": pattern, "window_minutes": minutes, "count": len(events),
                "more_available": bool(r.get("nextToken")), "events": events}

    # --- CloudTrail (what changed?) -------------------------------------------------------------
    async def cloudtrail_events(self, hours: int = 24, resource_name: str | None = None, username: str | None = None,
                                event_name: str | None = None, include_reads: bool = False, limit: int = 50) -> list[dict[str, Any]]:
        # LookupEvents accepts a single attribute.
        if resource_name:
            attr = {"AttributeKey": "ResourceName", "AttributeValue": resource_name}
        elif username:
            attr = {"AttributeKey": "Username", "AttributeValue": username}
        elif event_name:
            attr = {"AttributeKey": "EventName", "AttributeValue": event_name}
        else:
            attr = None if include_reads else {"AttributeKey": "ReadOnly", "AttributeValue": "false"}
        kw: dict[str, Any] = {"StartTime": datetime.now(timezone.utc) - timedelta(hours=hours), "MaxResults": min(limit, 50)}
        if attr:
            kw["LookupAttributes"] = [attr]
        r = await self._call("cloudtrail", "lookup_events", **kw)
        out = []
        for e in r.get("Events", []):
            out.append({"time": _iso(e.get("EventTime")), "event": e.get("EventName"), "source": e.get("EventSource"),
                        "user": e.get("Username"), "read_only": e.get("ReadOnly"),
                        "resources": [f"{x.get('ResourceType')}:{x.get('ResourceName')}" for x in e.get("Resources", [])][:5]})
        return out

    # --- CloudFormation ------------------------------------------------------------------------
    async def cloudformation(self, stack: str | None = None, limit: int = 40) -> dict[str, Any]:
        if not stack:
            bad = ["CREATE_FAILED", "ROLLBACK_IN_PROGRESS", "ROLLBACK_FAILED", "ROLLBACK_COMPLETE", "DELETE_FAILED",
                   "UPDATE_ROLLBACK_IN_PROGRESS", "UPDATE_ROLLBACK_FAILED", "UPDATE_ROLLBACK_COMPLETE",
                   "UPDATE_IN_PROGRESS", "CREATE_IN_PROGRESS", "UPDATE_FAILED", "IMPORT_ROLLBACK_FAILED"]
            r = await self._call("cloudformation", "list_stacks", StackStatusFilter=bad)
            return {"problem_or_in_progress_stacks": [{"name": s["StackName"], "status": s["StackStatus"],
                                                        "reason": s.get("StackStatusReason"),
                                                        "updated": _iso(s.get("LastUpdatedTime") or s.get("CreationTime"))}
                                                       for s in r.get("StackSummaries", [])][:limit]}
        r = await self._call("cloudformation", "describe_stack_events", StackName=stack)
        events = [{"time": _iso(e.get("Timestamp")), "resource": f"{e.get('ResourceType')} {e.get('LogicalResourceId')}",
                   "status": e.get("ResourceStatus"), "reason": e.get("ResourceStatusReason")}
                  for e in r.get("StackEvents", [])[:limit]]
        return {"stack": stack, "failed_events": [e for e in events if "FAILED" in (e["status"] or "")], "recent_events": events}

    # --- EC2 / ELB ------------------------------------------------------------------------------
    async def ec2_instances(self, name_filter: str | None = None, state: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        filters = []
        if name_filter:
            filters.append({"Name": "tag:Name", "Values": [f"*{name_filter}*"]})
        if state:
            filters.append({"Name": "instance-state-name", "Values": [state]})
        r = await self._call("ec2", "describe_instances", Filters=filters, MaxResults=min(max(limit, 5), 1000))
        out = []
        for res in r.get("Reservations", []):
            for i in res.get("Instances", []):
                tags = {t["Key"]: t["Value"] for t in i.get("Tags", [])}
                out.append({"id": i["InstanceId"], "name": tags.get("Name"), "state": (i.get("State") or {}).get("Name"),
                            "type": i.get("InstanceType"), "az": (i.get("Placement") or {}).get("AvailabilityZone"),
                            "private_ip": i.get("PrivateIpAddress"), "launched": _iso(i.get("LaunchTime")),
                            "state_reason": (i.get("StateReason") or {}).get("Message")})
        return out[:limit]

    async def target_health(self, load_balancer: str) -> dict[str, Any]:
        lbs = (await self._call("elbv2", "describe_load_balancers", Names=[load_balancer])).get("LoadBalancers", [])
        if not lbs:
            raise IntegrationError(f"AWS '{self.cfg.name}': load balancer '{load_balancer}' not found")
        lb = lbs[0]
        tgs = (await self._call("elbv2", "describe_target_groups", LoadBalancerArn=lb["LoadBalancerArn"])).get("TargetGroups", [])
        groups = []
        for tg in tgs[:20]:
            th = await self._call("elbv2", "describe_target_health", TargetGroupArn=tg["TargetGroupArn"])
            groups.append({"target_group": tg["TargetGroupName"], "port": tg.get("Port"),
                           "health_check_path": tg.get("HealthCheckPath"),
                           "targets": [{"id": t["Target"]["Id"], "port": t["Target"].get("Port"),
                                        "state": t["TargetHealth"]["State"], "reason": t["TargetHealth"].get("Reason"),
                                        "description": t["TargetHealth"].get("Description")}
                                       for t in th.get("TargetHealthDescriptions", [])]})
        return {"load_balancer": load_balancer, "state": (lb.get("State") or {}).get("Code"), "dns": lb.get("DNSName"),
                "target_groups": groups}
