"""Atlas session TTL guard (Lambda).

Scales every node group of an expired Atlas EKS cluster to zero. A cluster is Atlas's if it is tagged
project=atlas. It is expired if its `atlas-session-expires` tag (epoch seconds) is in the past, or, with
no such tag, if it is older than DEFAULT_TTL_HOURS. Already-scaled node groups are left alone, so running
every 30 minutes is idempotent.
"""

import os
import time

EXPIRES_TAG = "atlas-session-expires"


def is_expired(
    tags: dict[str, str], created_at: float, now: float, default_ttl_hours: float
) -> bool:
    raw = tags.get(EXPIRES_TAG)
    if raw is not None:
        try:
            return now >= float(raw)
        except ValueError:
            pass  # a malformed tag falls back to the age rule rather than keeping GPUs alive
    return now >= created_at + default_ttl_hours * 3600


def handler(event, context, eks=None, now=None):
    if eks is None:
        import boto3  # provided by the Lambda runtime; imported lazily so tests need no AWS SDK

        eks = boto3.client("eks")
    now = time.time() if now is None else now
    ttl = float(os.environ.get("DEFAULT_TTL_HOURS", "6"))
    scaled = []

    for page in eks.get_paginator("list_clusters").paginate():
        for name in page["clusters"]:
            cluster = eks.describe_cluster(name=name)["cluster"]
            tags = cluster.get("tags", {})
            if tags.get("project") != "atlas":
                continue
            if not is_expired(tags, cluster["createdAt"].timestamp(), now, ttl):
                continue
            for ng_page in eks.get_paginator("list_nodegroups").paginate(clusterName=name):
                for ng in ng_page["nodegroups"]:
                    scaling = eks.describe_nodegroup(clusterName=name, nodegroupName=ng)[
                        "nodegroup"
                    ]["scalingConfig"]
                    if scaling["desiredSize"] == 0:
                        continue
                    eks.update_nodegroup_config(
                        clusterName=name,
                        nodegroupName=ng,
                        scalingConfig={
                            "minSize": 0,
                            "maxSize": scaling["maxSize"],
                            "desiredSize": 0,
                        },
                    )
                    scaled.append(f"{name}/{ng}")
                    print(
                        f"scaled {name}/{ng} from {scaling['desiredSize']} to 0 (session expired)"
                    )

    return {"scaled": scaled}
