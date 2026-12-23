"""Mocked: the executor against an in-memory Kubernetes API. The same three actions
run against a real API server in tests/kind/test_executor_kind.py."""

import json
from datetime import UTC, datetime, timedelta

import httpx2 as httpx
import pytest

from atlas.domain.actions import ScaleServing, SetQueueGpuQuota, SetWorkloadPriority, State
from atlas.domain.recommendations import Finding
from atlas.executor import catalogue
from atlas.executor.run import Executor
from atlas.store import actions as store
from atlas.store import recommendations

START = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)
DEPLOYMENT = "/apis/apps/v1/namespaces/serving/deployments/llm"
JOB = "/apis/batch/v1/namespaces/batch/jobs/train"
QUEUE = f"{catalogue.KUEUE}/clusterqueues/"
SCALE = ScaleServing(deployment="llm", replicas=2)
QUOTA = SetQueueGpuQuota(serving=0, batch=2)
PRIORITY = SetWorkloadPriority(job="train", priority_class="serving-high")


def meta(name, **more):
    return {"name": name, "uid": f"uid-{name}", "generation": 1, "resourceVersion": "1", **more}


def queue(name, quota=1, used=0, pending=0):
    return {
        "metadata": meta(name),
        "spec": {
            "resourceGroups": [
                {
                    "flavors": [
                        {
                            "resources": [
                                {"name": "cpu", "nominalQuota": "3"},
                                {"name": catalogue.GPU, "nominalQuota": str(quota)},
                            ]
                        }
                    ]
                }
            ]
        },
        "status": {
            "pendingWorkloads": pending,
            "flavorsReservation": [
                {
                    "resources": [
                        {"name": "cpu", "total": "1"},
                        {"name": catalogue.GPU, "total": str(used)},
                    ]
                }
            ],
        },
    }


class Cluster:
    """Objects by path; JSON patch with the resourceVersion check; hooks to fail or interfere."""

    def __init__(self):
        self.objects = {
            DEPLOYMENT: {
                "metadata": meta("llm"),
                "spec": {
                    "replicas": 1,
                    "template": {
                        "spec": {"containers": [{"resources": {"limits": {catalogue.GPU: 1}}}]}
                    },
                },
                "status": {"availableReplicas": 1},
            },
            JOB: {"metadata": meta("train", labels={catalogue.PRIORITY_LABEL: "batch-low"})},
            f"{QUEUE}serving": queue("serving"),
            f"{QUEUE}batch": queue("batch", used=1, pending=1),
            f"{catalogue.KUEUE}/workloadpriorityclasses/serving-high": {"value": 1000},
            f"{catalogue.KUEUE}/workloads": {"items": []},
            f"{catalogue.KUEUE}/namespaces/batch/workloads": {"items": []},
        }
        self.patches = []
        self.before_patch = lambda: (
            None
        )  # another writer, or an outage, just before the PATCH lands
        self.on_request = lambda request: None

    def handle(self, request):
        self.on_request(request)
        path = request.url.path.removesuffix("/scale")
        if request.method == "PATCH":
            self.before_patch()
            return self.patch(path, json.loads(request.content))
        return httpx.Response(200, json=self.objects[path])

    def patch(self, path, ops):
        obj = self.objects[path]
        assert ops[0]["path"] == "/metadata/resourceVersion"
        if ops[0]["value"] != obj["metadata"]["resourceVersion"]:
            return httpx.Response(409, json={"message": "conflict"})
        *parents, last = [p.replace("~1", "/") for p in ops[1]["path"].split("/")[1:]]
        for part in parents:
            obj = obj[int(part)] if isinstance(obj, list) else obj[part]
        obj[last] = ops[1]["value"]
        self.patches.append((path.rsplit("/", 1)[1], ops[1]["value"]))
        self.touch(path)
        return httpx.Response(200, json=self.objects[path])

    def touch(self, path):
        """Any write, a status update included, gives the object a new resourceVersion."""
        m = self.objects[path]["metadata"]
        m["resourceVersion"] = str(int(m["resourceVersion"]) + 1)


class World:
    """A cluster, a store and an executor on a clock that moves only when the executor sleeps."""

    def __init__(self, path):
        self.cluster, self.time, self.path = Cluster(), START, path
        self.kube = httpx.Client(
            base_url="https://cluster", transport=httpx.MockTransport(self.cluster.handle)
        )
        self.on_sleep = lambda: None
        self.start_executor()

    def start_executor(self):
        self.conn = store.connect(self.path)
        self.executor = Executor(self.conn, self.kube, now=lambda: self.time, sleep=self.sleep)

    def sleep(self, seconds):
        self.time += timedelta(seconds=seconds)
        self.on_sleep()

    def approved(self, change):
        action = store.propose(
            self.conn, change, catalogue.observe(self.kube, change), "ali", self.time
        )
        return store.approve(self.conn, action.id, action.digest, "ali", self.time)

    def run(self, change):
        self.approved(change)
        return self.executor.run_next()

    def last(self):
        return store.list_activity(self.conn)[0].detail


@pytest.fixture
def world(tmp_path):
    return World(tmp_path / "atlas.db")


def available(world, n):
    world.cluster.objects[DEPLOYMENT]["status"]["availableReplicas"] = n


def unreachable(*_):
    raise httpx.ConnectError("https://secret-endpoint.eks.amazonaws.com")


def test_nothing_approved_nothing_done(world):
    store.propose(world.conn, SCALE, catalogue.observe(world.kube, SCALE), "rule:R2", world.time)
    assert world.executor.run_next() is None
    assert world.cluster.patches == []


def test_scale_is_verified_once_the_replicas_are_available(world):
    world.on_sleep = lambda: available(world, 2)
    assert world.run(SCALE).state is State.VERIFIED
    assert world.cluster.patches == [("llm", 2)]
    assert world.last() == "2 of 2 available"


def test_scale_rolls_back_at_the_end_of_its_window(world):
    assert world.run(SCALE).state is State.ROLLED_BACK
    assert world.cluster.patches == [("llm", 2), ("llm", 1)]
    assert world.time - START == catalogue.WINDOWS["scale_serving"]
    assert "1 of 2 available" in world.last()


def test_quota_lowers_one_queue_before_raising_the_other(world):
    world.on_sleep = lambda: world.cluster.objects.update(
        {f"{QUEUE}batch": queue("batch", quota=2, used=2)}
    )
    assert world.run(QUOTA).state is State.VERIFIED
    assert world.cluster.patches == [("serving", "0"), ("batch", "2")]


@pytest.mark.parametrize(
    ("status", "at", "state"),
    [
        ("True", START, State.ROLLED_BACK),
        ("True", START - timedelta(hours=1), State.VERIFIED),
        ("False", START, State.VERIFIED),
    ],
)
def test_quota_rolls_back_on_an_eviction_it_caused(world, status, at, state):
    world.cluster.objects[f"{QUEUE}batch"] = queue("batch", used=2)
    evicted = {
        "type": "Evicted",
        "status": status,
        "message": "preempted",
        "lastTransitionTime": at.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    world.cluster.objects[f"{catalogue.KUEUE}/workloads"]["items"] = [
        {"metadata": {"name": "w"}, "status": {"conditions": [evicted]}}
    ]
    assert world.run(QUOTA).state is state
    if state is State.ROLLED_BACK:
        assert world.cluster.patches[2:] == [("batch", "1"), ("serving", "1")]


def test_priority_is_verified_on_the_kueue_workload(world):
    def kueue_reacts():
        world.cluster.objects[f"{catalogue.KUEUE}/namespaces/batch/workloads"]["items"] = [
            {"metadata": {"ownerReferences": [{"uid": "uid-other"}]}, "spec": {"priority": 5}},
            {"metadata": {"ownerReferences": [{"uid": "uid-train"}]}, "spec": {"priority": 1000}},
        ]

    world.on_sleep = kueue_reacts
    assert world.run(PRIORITY).state is State.VERIFIED
    assert world.cluster.patches == [("train", "serving-high")]


def test_status_updates_do_not_void_an_approval(world):
    world.approved(QUOTA)
    world.cluster.objects[f"{QUEUE}batch"] = queue("batch", used=2)
    world.cluster.touch(f"{QUEUE}batch")
    assert world.executor.run_next().state is State.VERIFIED


@pytest.mark.parametrize("field", ["replicas", "generation", "uid"])
def test_a_target_changed_since_approval_is_left_alone(world, field):
    world.approved(SCALE)
    deployment = world.cluster.objects[DEPLOYMENT]
    deployment["spec" if field == "replicas" else "metadata"][field] = 7
    assert world.executor.run_next().state is State.FAILED
    assert world.cluster.patches == []
    assert "changed since the action was proposed" in world.last()


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (ScaleServing(deployment="llm", replicas=1), "nothing to change"),
        (ScaleServing(deployment="llm", replicas=3), "3 GPUs needed, the queues hold 2"),
        (SetQueueGpuQuota(serving=2, batch=2), "add up to the same total"),
        (SetQueueGpuQuota(serving=2, batch=0), "batch is using 1 GPUs"),
    ],
)
def test_bounds_are_checked_before_anything_is_written(world, change, problem):
    assert world.run(change).state is State.FAILED
    assert world.cluster.patches == []
    assert problem in world.last()


def test_a_job_without_a_priority_class_is_refused(world):
    world.cluster.objects[JOB]["metadata"]["labels"] = {}
    assert world.run(PRIORITY).state is State.FAILED
    assert "refuse to remove one" in world.last()


def test_a_write_racing_a_status_update_reads_again_and_succeeds(world):
    def status_update():
        world.cluster.before_patch = lambda: None
        world.cluster.touch(DEPLOYMENT)

    world.cluster.before_patch = status_update
    world.on_sleep = lambda: available(world, 2)
    assert world.run(SCALE).state is State.VERIFIED
    assert world.cluster.patches == [("llm", 2)]


def test_a_write_racing_another_writer_does_not_overwrite_them(world):
    def someone_scales():
        world.cluster.before_patch = lambda: None
        world.cluster.objects[DEPLOYMENT]["spec"]["replicas"] = 0
        world.cluster.touch(DEPLOYMENT)

    world.cluster.before_patch = someone_scales
    assert world.run(SCALE).state is State.FAILED
    assert world.cluster.patches == []
    assert "changed by someone else" in world.last()


def test_half_a_quota_change_is_undone(world):
    original = world.cluster.patch

    def batch_is_refused(path, ops):
        if path.endswith("batch"):
            return httpx.Response(403, json={"message": "forbidden"})
        return original(path, ops)

    world.cluster.patch = batch_is_refused
    assert world.run(QUOTA).state is State.FAILED
    assert world.cluster.patches == [("serving", "0"), ("serving", "1")]


def test_a_failed_undo_asks_for_a_person(world):
    def someone_scales():
        world.cluster.objects[DEPLOYMENT]["spec"]["replicas"] = 5

    world.on_sleep = someone_scales
    assert world.run(SCALE).state is State.FAILED
    assert "check the target by hand" in world.last()
    assert world.cluster.patches == [("llm", 2)]


def test_an_outage_during_verification_is_waited_out(world):
    def outage_then_recovery():
        world.cluster.on_request = unreachable
        if world.time - START > timedelta(minutes=2):
            world.cluster.on_request = lambda request: None
            available(world, 2)

    world.on_sleep = outage_then_recovery
    assert world.run(SCALE).state is State.VERIFIED
    assert world.cluster.patches == [("llm", 2)]


def test_a_lost_reply_does_not_write_twice(world):
    original = world.cluster.patch

    def applied_but_reply_lost(path, ops):
        original(path, ops)
        world.cluster.patch = original
        unreachable()

    world.cluster.patch = applied_but_reply_lost
    world.on_sleep = lambda: available(world, 2)
    assert world.run(SCALE).state is State.VERIFIED
    assert world.cluster.patches == [("llm", 2)]


def test_an_unreachable_cluster_fails_without_naming_the_endpoint(world):
    world.approved(SCALE)
    world.cluster.on_request = unreachable
    assert world.executor.run_next().state is State.FAILED
    assert "unreachable" in world.last() and "amazonaws" not in world.last()


class Crash(BaseException):
    pass


def crash(*_):
    raise Crash


@pytest.mark.parametrize(
    ("ready", "minutes_down", "state"),
    [
        (2, 0, State.VERIFIED),
        (2, 60, State.VERIFIED),  # it worked while the executor was down
        (1, 60, State.ROLLED_BACK),  # the window ran out meanwhile
    ],
)
def test_restart_while_verifying(world, ready, minutes_down, state):
    world.on_sleep = crash
    with pytest.raises(Crash):
        world.run(SCALE)
    world.on_sleep = lambda: None
    world.time += timedelta(minutes=minutes_down)
    available(world, ready)
    world.start_executor()
    world.executor.resume()
    assert store.get(world.conn, 1).state is state


@pytest.mark.parametrize("crash_at", ["serving", "batch"])
def test_restart_halfway_through_a_write_restores_everything(world, crash_at):
    original = world.cluster.patch

    def patch(path, ops):
        if path.endswith(crash_at):
            raise Crash
        return original(path, ops)

    world.cluster.patch = patch
    with pytest.raises(Crash):
        world.run(QUOTA)
    world.cluster.patch = original
    world.start_executor()
    world.executor.resume()
    assert store.get(world.conn, 1).state is State.ROLLED_BACK
    assert catalogue.observe(world.kube, QUOTA).before == {"serving": 1, "batch": 1}
    assert any(a.detail == "executor restarted" for a in store.list_activity(world.conn))


# Actions proposed from a recommendation


def overload(world, firing=True):
    found = [
        Finding(rule="R2-out", target=SCALE.target, status="firing", problem="slow", change=SCALE)
    ]
    windows = {"R2-out": timedelta(minutes=5)}
    recommendations.record(world.conn, found if firing else [], windows, world.time)


def approve_recommended(world):
    overload(world)
    [rec] = recommendations.list_recommendations(world.conn)
    observed = catalogue.observe(world.kube, SCALE)
    action = store.propose(world.conn, SCALE, observed, "rule:R2-out", world.time, rec.id)
    store.approve(world.conn, action.id, action.digest, "ali", world.time)


@pytest.mark.parametrize(
    ("minutes", "firing", "problem"),
    [(1, False, "no longer fires"), (3, None, "nobody has checked")],
)
def test_a_recommendation_that_no_longer_holds_is_not_carried_out(world, minutes, firing, problem):
    approve_recommended(world)
    world.time += timedelta(minutes=minutes)
    if firing is not None:
        overload(world, firing)
    assert world.executor.run_next().state is State.FAILED
    assert problem in world.last()
    assert world.cluster.patches == []


@pytest.mark.parametrize(("relieved_after", "state"), [(8, "verified"), (99, "rolled_back")])
def test_a_recommended_scale_out_must_end_the_overload(world, relieved_after, state):
    approve_recommended(world)

    def tick():
        available(world, 2)
        overload(world, firing=world.time - START < timedelta(minutes=relieved_after))

    world.on_sleep = tick
    assert world.executor.run_next().state == state
    if state == "rolled_back":
        assert world.time - START == timedelta(minutes=30)
        assert "overload" in world.last()
        assert world.cluster.patches == [("llm", 2), ("llm", 1)]
