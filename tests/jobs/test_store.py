"""测试 JobStore：创建、读取、保存、列表、并发写。"""

import threading
from pathlib import Path

import pytest

from vidlens.errors import ErrorCode, VidLensError
from vidlens.jobs.store import JobStore
from vidlens.models import JobStatus, Platform, ResolvedLink


def make_link(
    url: str = "https://www.youtube.com/watch?v=abc",
    platform: Platform = Platform.YOUTUBE,
) -> ResolvedLink:
    return ResolvedLink(url=url, platform=platform)


# ── 创建任务（spec：创建任务）──────────────────────────────────────────────
def test_create_returns_job_with_queued_status(tmp_path: Path) -> None:
    """Scenario: 创建任务 — 创建接口返回 201 和任务信息，状态为 queued"""
    store = JobStore(tmp_path)
    job = store.create("看看 https://youtu.be/abc", make_link())
    assert job.status == JobStatus.QUEUED
    assert job.platform == Platform.YOUTUBE
    assert job.input == "看看 https://youtu.be/abc"
    assert job.url == "https://www.youtube.com/watch?v=abc"
    assert job.progress == 0


def test_create_generates_valid_id_format(tmp_path: Path) -> None:
    """ID 格式应符合 YYYYMMDD-HHMMSS-xxxxxx（6位小写字母数字）"""
    import re

    store = JobStore(tmp_path)
    job = store.create("test", make_link())
    assert re.match(r"^\d{8}-\d{6}-[a-z0-9]{6}$", job.id)


def test_create_persists_job_json(tmp_path: Path) -> None:
    """创建后 job.json 文件存在"""
    store = JobStore(tmp_path)
    job = store.create("test", make_link())
    assert (tmp_path / job.id / "job.json").exists()


# ── 读取任务 ───────────────────────────────────────────────────────────────
def test_get_existing_job(tmp_path: Path) -> None:
    store = JobStore(tmp_path)
    job = store.create("test", make_link())
    fetched = store.get(job.id)
    assert fetched.id == job.id
    assert fetched.status == JobStatus.QUEUED


def test_get_nonexistent_raises_not_found(tmp_path: Path) -> None:
    """不存在的任务 → NOT_FOUND"""
    store = JobStore(tmp_path)
    with pytest.raises(VidLensError) as exc_info:
        store.get("20260101-000000-aaaaaa")
    assert exc_info.value.code == ErrorCode.NOT_FOUND


def test_get_invalid_id_raises_not_found(tmp_path: Path) -> None:
    """非法 ID（路径穿越）→ NOT_FOUND，防止目录穿越"""
    store = JobStore(tmp_path)
    with pytest.raises(VidLensError) as exc_info:
        store.get("../../etc/passwd")
    assert exc_info.value.code == ErrorCode.NOT_FOUND


# ── 保存任务 ───────────────────────────────────────────────────────────────
def test_save_updates_job(tmp_path: Path) -> None:
    store = JobStore(tmp_path)
    job = store.create("test", make_link())
    job.__dict__["status"] = JobStatus.RUNNING
    store.save(job)
    fetched = store.get(job.id)
    assert fetched.status == JobStatus.RUNNING


# ── 列表（spec：列表排序）──────────────────────────────────────────────────
def test_list_returns_jobs_in_desc_order(tmp_path: Path) -> None:
    """Scenario: 列表按创建时间倒序"""
    store = JobStore(tmp_path)
    j1 = store.create("first", make_link())
    store.create("second", make_link())
    j3 = store.create("third", make_link())
    jobs = store.list()
    ids = [j.id for j in jobs]
    assert ids[0] == j3.id
    assert ids[-1] == j1.id


def test_list_respects_limit(tmp_path: Path) -> None:
    store = JobStore(tmp_path)
    for i in range(5):
        store.create(f"test{i}", make_link())
    assert len(store.list(limit=3)) == 3


def test_list_empty_when_no_jobs(tmp_path: Path) -> None:
    store = JobStore(tmp_path)
    assert store.list() == []


# ── 并发写不损坏（spec：store 并发写不损坏）──────────────────────────────
def test_concurrent_saves_do_not_corrupt(tmp_path: Path) -> None:
    """Scenario: 多线程并发保存同一任务，job.json 不损坏"""
    store = JobStore(tmp_path)
    job = store.create("test", make_link())
    errors: list[Exception] = []

    def writer() -> None:
        for _ in range(20):
            try:
                j = store.get(job.id)
                store.save(j)
            except Exception as e:
                errors.append(e)

    threads = [threading.Thread(target=writer) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    # 文件必须仍可解析
    fetched = store.get(job.id)
    assert fetched.id == job.id


# ── job_dir ────────────────────────────────────────────────────────────────
def test_job_dir_returns_correct_path(tmp_path: Path) -> None:
    store = JobStore(tmp_path)
    job = store.create("test", make_link())
    assert store.job_dir(job.id) == tmp_path / job.id
