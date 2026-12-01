from copy import deepcopy

import pytest

from scripts.group_jobs import build_display


def _job(job_id, *, text="开发岗\n本科\n北京市"):
    """构造有可追溯岗位标识及公开列表证据的测试记录。"""
    return {
        "source_site": "example.test",
        "source_job_id": job_id,
        "title": "开发岗",
        "company_name": "测试集团",
        "locations": ["北京市"],
        "published_on": "2026-12-01",
        "deadline_kind": "no_fixed",
        "platform_detail_url": f"https://example.test/jobs/{job_id}",
        "sources": [{
            "source_kind": "search_result",
            "url": "https://example.test/jobs",
            "raw_text": text,
            "fetched_at": "2026-12-02T00:00:00+08:00",
        }],
    }


def test_identical_listings_share_display_but_preserve_each_record():
    """核对同卡分组、链接和快照定位，并确保原数据未更动。"""
    first, second = _job("a"), _job("b")
    second["sources"][0]["url"] += "?query=开发"
    snapshot = {"jobs": [first, second]}
    unchanged = deepcopy(snapshot)
    report = build_display(snapshot, "jobs.json")
    assert (report["snapshot_job_count"], report["display_entry_count"]) == (2, 1)
    assert (report["identical_public_card_group_count"], report["grouped_source_job_count"]) == (1, 2)
    entry = report["entries"][0]
    assert entry["identity_status"] == "same_public_card_identity_unverified"
    assert entry["public_listing_text"] == first["sources"][0]["raw_text"]
    assert [item["source_job_id"] for item in entry["original_records"]] == ["a", "b"]
    assert [item["snapshot_pointer"] for item in entry["original_records"]] == ["/jobs/0", "/jobs/1"]
    assert entry["original_records"][1]["sources"][0]["url"].endswith("?query=开发")
    assert snapshot == unchanged


@pytest.mark.parametrize("difference", ["degree", "city", "code", "official_source"])
def test_differing_or_independently_identifiable_jobs_do_not_group(difference):
    """保留学历或地点不同及存在独立招聘标识的岗位。"""
    first, second = _job("a"), _job("b")
    if difference == "degree":
        second["sources"][0]["raw_text"] = "开发岗\n硕士\n北京市"
    elif difference == "city":
        second["locations"] = ["上海市"]
    elif difference == "code":
        second["employer_job_code"] = "J2027"
    else:
        second["sources"].append({"source_kind": "original_public_page", "url": "https://example.test/ad"})
    assert build_display({"jobs": [first, second]}, "jobs.json")["display_entry_count"] == 2
