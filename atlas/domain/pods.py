"""Which pods hold GPUs. Shared by the fleet and serving views so both count GPUs the same way."""

GPU = "nvidia.com/gpu"


def holds_resources(pod: dict) -> bool:
    """Placed on a node and not finished: the scheduler still counts its requests against that node."""
    return bool(pod["spec"].get("nodeName")) and pod.get("status", {}).get("phase") not in (
        "Succeeded",
        "Failed",
    )


def gpu_requests(pod: dict) -> float:
    containers = pod["spec"].get("containers", [])
    return sum(float(c.get("resources", {}).get("requests", {}).get(GPU, 0)) for c in containers)
