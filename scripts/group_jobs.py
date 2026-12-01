"""从完整岗位快照生成保留逐岗证据的展示分组。"""

import argparse
import json
import os
import re
from pathlib import Path


def _card_key(job, listing):
    """只用完全一致的匿名公开卡片合并展示，保留可独立核对的招聘岗位。"""
    if (
        not listing
        or len(job["sources"]) != 1
        or not listing.get("raw_text", "").strip()
        or job.get("employer_job_code")
        or re.search(r"\bJ\d+\b", job["title"], re.IGNORECASE)
    ):
        return None
    return (
        job["source_site"], job["title"], job["company_name"], job.get("employer_name"),
        job.get("company_source_id"), tuple(job["locations"]), job.get("published_on"),
        job.get("deadline_kind"), job.get("deadline_on"), job.get("deadline_at"),
        listing["raw_text"],
    )


def build_display(snapshot, snapshot_path):
    """按完整列表卡原文生成展示条目和逐岗来源引用。"""
    entries, shared_entries, source_ids = [], {}, set()
    for index, job in enumerate(snapshot["jobs"]):
        identity = (job["source_site"], job["source_job_id"])
        if identity in source_ids:
            raise ValueError(f"完整快照包含重复站内 ID {identity}")
        source_ids.add(identity)
        sources = job["sources"]
        listing = next(
            (source for source in sources if source["source_kind"] == "search_result"
             and source.get("raw_text")),
            None,
        )
        key = _card_key(job, listing)
        entry = shared_entries.get(key)
        if entry is None:
            entry = {
                "title": job["title"],
                "company_name": job["company_name"],
                "locations": job["locations"],
                "identity_status": "single_platform_record",
                "public_listing_text": listing["raw_text"] if listing else None,
                "original_records": [],
            }
            entries.append(entry)
            if key is not None:
                shared_entries[key] = entry
        else:
            entry["identity_status"] = "same_public_card_identity_unverified"
        entry["original_records"].append({
            "source_site": identity[0],
            "source_job_id": identity[1],
            "platform_detail_url": job.get("platform_detail_url"),
            "snapshot_pointer": f"/jobs/{index}",
            "sources": [
                {
                    "source_kind": source["source_kind"],
                    "url": source["url"],
                    "fetched_at": source.get("fetched_at"),
                }
                for source in sources
            ],
        })

    grouped = [entry for entry in entries if len(entry["original_records"]) > 1]
    return {
        "format_version": 1,
        "snapshot_path": snapshot_path,
        "snapshot_job_count": len(source_ids),
        "display_entry_count": len(entries),
        "identical_public_card_group_count": len(grouped),
        "grouped_source_job_count": sum(len(entry["original_records"]) for entry in grouped),
        "grouping_note": "相同公开列表卡只展示一次，组内实际空缺身份待核实。每条记录的 JSON Pointer 指向完整岗位快照。",
        "entries": entries,
    }


def main():
    """读取指定完整快照并输出 JSON 展示索引。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("delivery/jobs.json"))
    parser.add_argument("--output", type=Path, default=Path("delivery/岗位去重合并.json"))
    args = parser.parse_args()
    if args.source.resolve() == args.output.resolve():
        parser.error("展示文件与完整岗位快照必须使用不同路径")
    snapshot = json.loads(args.source.read_text(encoding="utf-8-sig"))
    snapshot_path = Path(os.path.relpath(args.source, args.output.parent)).as_posix()
    report = build_display(snapshot, snapshot_path)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
