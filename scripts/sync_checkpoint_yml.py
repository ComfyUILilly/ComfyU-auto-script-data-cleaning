# -*- coding: utf-8 -*-
"""checkpoint.yml sync pipeline."""
import argparse
import json
import os
import sys
from typing import Any, Dict, List, Optional, Tuple

from ruamel.yaml.comments import CommentedMap


script_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if script_dir not in sys.path:
    sys.path.insert(0, script_dir)

from utils import ConfigLoader, SafeTensorsReader, TagProcessor, YAMLHandler


DEFAULT_SKIP = False
AUTO_SKIP = "auto"
DEFAULT_WEIGHT = 3
DEFAULT_FAVORITES = 1
DEFAULT_STEPS = [30]
DEFAULT_CFG = [4.0]
DEFAULT_SAMPLER = ["euler_ancestral"]

POSITIVE_QUALITY_HINTS = {
    "masterpiece",
    "best quality",
    "high quality",
    "amazing quality",
    "very aesthetic",
    "aesthetic",
    "absurdres",
    "highres",
    "hi res",
    "ultra detailed",
    "extremely detailed",
    "highly detailed",
    "detailed",
    "newest",
    "official art",
    "official style",
}

NEGATIVE_QUALITY_HINTS = {
    "worst quality",
    "low quality",
    "normal quality",
    "bad quality",
    "lowres",
    "blurry",
    "out of focus",
    "jpeg artifacts",
    "compression artifacts",
    "bad anatomy",
    "bad proportions",
    "bad hands",
    "deformed",
    "mutated",
    "ugly",
}

ANIME_HINTS = {
    "anime",
    "anime screencap",
    "anime coloring",
    "2d",
    "cel shading",
    "official art",
    "official style",
}


def configure_console_encoding() -> None:
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if stream and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def get_checkpoint_file_map(checkpoint_dir: str) -> Dict[str, str]:
    if not os.path.exists(checkpoint_dir):
        return {}
    file_map: Dict[str, str] = {}
    for filename in os.listdir(checkpoint_dir):
        if filename.endswith(".safetensors"):
            file_map[filename[:-len(".safetensors")]] = os.path.join(checkpoint_dir, filename)
    return dict(sorted(file_map.items()))


def backup_entries_without_checkpoint_files(
    yml_path: str,
    yml_data: Dict[str, Any],
    file_map: Dict[str, str],
    yaml_handler: YAMLHandler,
    dry_run: bool = False,
) -> Tuple[int, set]:
    """체크포인트 파일이 없는 최상위 YAML 항목을 checkpoint.yml.bak으로 이동합니다."""
    file_keys = set(file_map)
    obsolete_keys = sorted(
        key for key in yml_data.keys()
        if key and key not in file_keys
    )
    if not obsolete_keys:
        print("  백업 대상 없음")
        return 0, set()

    backup_path = yml_path + ".bak"
    backup_data: Dict[str, Any] = {}
    if os.path.exists(backup_path):
        backup_data = yaml_handler.load(backup_path)
        if not isinstance(backup_data, dict):
            print(f"  오류: 기존 백업 파일을 읽을 수 없어 이동을 중단합니다: {backup_path}")
            return 0, set()

    for key in obsolete_keys:
        print(f"    - 백업 대상: {key}")

    if dry_run:
        return len(obsolete_keys), set(obsolete_keys)

    # 기존 백업의 동일 키는 덮어쓰지 않습니다.
    for key in obsolete_keys:
        if key not in backup_data:
            backup_data[key] = yml_data[key]

    # 백업이 정상적으로 기록된 뒤에만 원본에서 제거합니다.
    if not yaml_handler.save(backup_path, backup_data):
        print(f"  오류: 백업 저장 실패. 원본은 유지했습니다: {backup_path}")
        return 0, set()

    for key in obsolete_keys:
        del yml_data[key]

    if not yaml_handler.save(yml_path, yml_data):
        print("  오류: 백업은 저장했지만 원본 checkpoint.yml 저장에 실패했습니다.")
        print(f"  백업 파일을 확인하세요: {backup_path}")
        return 0, set()

    print(f"  백업 완료: {len(obsolete_keys)}개 -> {backup_path}")
    return len(obsolete_keys), set(obsolete_keys)



def ensure_leading_empty_entries(
    yml_path: str,
    leading_empty_entry: str,
    count: int,
    dry_run: bool = False,
) -> int:
    """checkpoint.yml 맨 앞에 설정된 빈 키 템플릿을 지정 개수만큼 유지합니다."""
    if count <= 0 or not leading_empty_entry:
        return 0

    try:
        with open(yml_path, "r", encoding="utf-8") as stream:
            lines = stream.readlines()
    except Exception as exc:
        print(f"  경고: leading empty entry 확인 실패: {exc}")
        return 0

    idx = 0
    while idx < len(lines) and not lines[idx].strip():
        idx += 1

    existing_count = 0
    current = idx
    while current < len(lines) and lines[current].startswith("''"):
        existing_count += 1
        current += 1
        while current < len(lines):
            line = lines[current]
            if line.startswith("  ") or line.startswith("#") or not line.strip():
                current += 1
                continue
            break

    desired_prefix = leading_empty_entry * count
    remainder = "".join(lines[current:]).lstrip("\\r\\n")
    new_content = desired_prefix + remainder
    original_content = "".join(lines)

    if original_content == new_content:
        return 0

    if dry_run:
        print(f"  leading empty key 추가 예정: {count}개")
        return max(count, existing_count)

    import tempfile
    import shutil

    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=os.path.dirname(yml_path),
            delete=False,
            suffix=".tmp",
        ) as temp_file:
            temp_file.write(new_content)
            temp_path = temp_file.name

        try:
            os.replace(temp_path, yml_path)
        except PermissionError:
            shutil.copy2(temp_path, yml_path)
            os.remove(temp_path)
        return max(count, existing_count)
    except Exception as exc:
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass
        print(f"  오류: leading empty key 저장 실패: {exc}")
        return 0


def split_prompt_tags(text: str) -> List[str]:
    if not text:
        return []
    normalized_text = text.replace("\r", "\n").replace("\n", ",")
    return [part.strip() for part in normalized_text.split(",") if part.strip()]


def join_tags(tags: List[str], fallback: str = "") -> str:
    tags = [tag for tag in tags if tag and tag.strip()]
    return ", ".join(tags) if tags else fallback


def is_positive_quality_tag(tag: str) -> bool:
    normalized = TagProcessor.normalize_tag(tag)
    return (
        normalized in POSITIVE_QUALITY_HINTS
        or "quality" in normalized
        or normalized in {"absurdres", "highres", "hi res", "newest"}
    )


def is_negative_quality_tag(tag: str) -> bool:
    normalized = TagProcessor.normalize_tag(tag)
    return (
        normalized in NEGATIVE_QUALITY_HINTS
        or "quality" in normalized
        or normalized in {"lowres", "blurry"}
    )


def is_anime_tag(tag: str) -> bool:
    return TagProcessor.normalize_tag(tag) in ANIME_HINTS


def split_positive_prompt(text: str) -> Dict[str, str]:
    checkpoint_tags: List[str] = []
    quality_tags: List[str] = []
    anime_tags: List[str] = []

    for tag in split_prompt_tags(text):
        if is_anime_tag(tag):
            anime_tags.append(tag)
        elif is_positive_quality_tag(tag):
            quality_tags.append(tag)
        else:
            checkpoint_tags.append(tag)

    return {
        "checkpoint": join_tags(checkpoint_tags, " "),
        "quality": join_tags(quality_tags, " "),
        "anime": join_tags(anime_tags, ""),
    }


def split_negative_prompt(text: str) -> Dict[str, str]:
    checkpoint_tags: List[str] = []
    quality_tags: List[str] = []

    for tag in split_prompt_tags(text):
        if is_negative_quality_tag(tag):
            quality_tags.append(tag)
        else:
            checkpoint_tags.append(tag)

    return {
        "checkpoint": join_tags(checkpoint_tags, "  "),
        "quality": join_tags(quality_tags, " ,"),
    }


def extract_prompts_from_workflow(workflow: Dict[str, Any]) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    positive_candidates: List[str] = []
    negative_candidates: List[str] = []

    for node in workflow.get("nodes", []):
        node_type = str(node.get("type", ""))
        values = node.get("widgets_values", []) or []

        if node_type == "CheckpointLoaderSimple" and values:
            result["source_checkpoint"] = os.path.splitext(str(values[0]))[0]

        if node_type == "KSampler" and len(values) >= 5:
            result["steps"] = [values[2]]
            result["cfg"] = [values[3]]
            result["sampler_name"] = [values[4]]

        if node_type == "CLIPTextEncode" and values and isinstance(values[0], str):
            text = values[0].strip()
            if not text:
                continue
            normalized = TagProcessor.normalize_tag(text)
            if any(hint in normalized for hint in ("worst quality", "low quality", "bad anatomy", "negative")):
                negative_candidates.append(text)
            else:
                positive_candidates.append(text)

    if positive_candidates:
        result["positive_prompt"] = max(positive_candidates, key=len)
    if negative_candidates:
        result["negative_prompt"] = max(negative_candidates, key=len)
    return result


def extract_prompts_from_prompt_json(prompt_json: Dict[str, Any]) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    for node in prompt_json.values():
        if not isinstance(node, dict):
            continue
        if str(node.get("class_type", "")) != "CheckpointLoaderSimple":
            continue
        ckpt_name = (node.get("inputs", {}) or {}).get("ckpt_name")
        if ckpt_name:
            result["source_checkpoint"] = os.path.splitext(str(ckpt_name))[0]
    return result


def extract_metadata_from_file(file_path: str) -> Dict[str, Any]:
    metadata_result: Dict[str, Any] = {}
    # safe_open(framework='pt') 대신 헤더 직접 파싱으로 torch 로드를 제거합니다.
    metadata = SafeTensorsReader.read_metadata(file_path)
    if not metadata:
        return metadata_result

    prompt_raw = metadata.get("prompt")
    workflow_raw = metadata.get("workflow")

    if workflow_raw:
        try:
            metadata_result.update(extract_prompts_from_workflow(json.loads(workflow_raw)))
        except Exception:
            pass

    if prompt_raw:
        try:
            prompt_data = json.loads(prompt_raw)
            for key, value in extract_prompts_from_prompt_json(prompt_data).items():
                metadata_result.setdefault(key, value)
        except Exception:
            pass

    if metadata_result.get("positive_prompt"):
        metadata_result["positive"] = split_positive_prompt(metadata_result["positive_prompt"])
    if metadata_result.get("negative_prompt"):
        metadata_result["negative"] = split_negative_prompt(metadata_result["negative_prompt"])
    return metadata_result


def ensure_scalar(parent: Dict[str, Any], key: str, default: Any) -> bool:
    if key in parent:
        return False
    parent[key] = default
    return True


def ensure_list(parent: Dict[str, Any], key: str, default: List[Any]) -> bool:
    value = parent.get(key)
    if isinstance(value, list) and value:
        return False
    parent[key] = list(default)
    return True


def ensure_mapping(parent: Dict[str, Any], key: str) -> Dict[str, Any]:
    value = parent.get(key)
    if not isinstance(value, dict):
        parent[key] = {}
    return parent[key]


def should_mark_auto_skip(value: Any) -> bool:
    if value is None:
        return True
    if value is False:
        return True
    if isinstance(value, int):
        return value == 0
    if isinstance(value, str):
        return value.strip().lower() in {"", "false", "0"}
    return False


def is_placeholder_text(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    return value.strip() in {"", ",", " ,"}


def apply_metadata_to_entry(entry: Dict[str, Any], metadata: Dict[str, Any]) -> int:
    changes = 0
    changes += int(ensure_list(entry, "steps", metadata.get("steps") or DEFAULT_STEPS))
    changes += int(ensure_list(entry, "cfg", metadata.get("cfg") or DEFAULT_CFG))
    changes += int(ensure_list(entry, "sampler_name", metadata.get("sampler_name") or DEFAULT_SAMPLER))

    if not (metadata.get("positive") or metadata.get("negative")):
        return changes

    negative = ensure_mapping(entry, "negative")
    negative_meta = metadata.get("negative", {})
    if negative_meta:
        if "checkpoint" not in negative or is_placeholder_text(negative.get("checkpoint")):
            negative["checkpoint"] = negative_meta.get("checkpoint", "  ")
            changes += 1
        if "quality" not in negative or is_placeholder_text(negative.get("quality")):
            negative["quality"] = negative_meta.get("quality", " ,")
            changes += 1

    positive = ensure_mapping(entry, "positive")
    positive_meta = metadata.get("positive", {})
    if positive_meta:
        if "checkpoint" not in positive or is_placeholder_text(positive.get("checkpoint")):
            positive["checkpoint"] = positive_meta.get("checkpoint", " ")
            changes += 1
        if "quality" not in positive or is_placeholder_text(positive.get("quality")):
            positive["quality"] = positive_meta.get("quality", " ")
            changes += 1
        if "anime" not in positive or is_placeholder_text(positive.get("anime")):
            positive["anime"] = positive_meta.get("anime", "")
            changes += 1

    return changes


def normalize_entry(entry: Dict[str, Any], metadata: Optional[Dict[str, Any]] = None) -> int:
    metadata = metadata or {}
    changes = 0
    changes += int(ensure_scalar(entry, "skip", DEFAULT_SKIP))
    changes += int(ensure_scalar(entry, "weight", DEFAULT_WEIGHT))
    changes += apply_metadata_to_entry(entry, metadata)
    return changes


def reorder_entry_keys(entry: Dict[str, Any]) -> CommentedMap:
    reordered = CommentedMap()
    reordered["weight"] = entry.get("weight", DEFAULT_WEIGHT)
    if "favorites" in entry:
        reordered["favorites"] = entry["favorites"]
    reordered["skip"] = entry.get("skip", DEFAULT_SKIP)
    if "favorites" not in entry:
        reordered.yaml_set_comment_before_after_key("skip", before=f"favorites: {DEFAULT_FAVORITES}")

    for key, value in entry.items():
        if key in {"weight", "favorites", "skip"}:
            continue
        reordered[key] = value
    return reordered


def render_new_entry_text(key: str, metadata: Dict[str, Any]) -> str:
    lines = [
        f"'{key}':",
        f"  weight: {DEFAULT_WEIGHT}",
        f"  #favorites: {DEFAULT_FAVORITES}",
        f"  skip: {AUTO_SKIP}",
    ]

    steps = metadata.get("steps") or DEFAULT_STEPS
    cfg = metadata.get("cfg") or DEFAULT_CFG
    sampler = metadata.get("sampler_name") or DEFAULT_SAMPLER

    lines.append("  steps:")
    for item in steps:
        lines.append(f"  - {item}")

    lines.append("  cfg:")
    for item in cfg:
        lines.append(f"  - {item}")

    negative_meta = metadata.get("negative")
    positive_meta = metadata.get("positive")

    if negative_meta:
        negative_checkpoint = negative_meta.get("checkpoint", "  ").replace("'", "''")
        negative_quality = negative_meta.get("quality", " ,").replace("'", "''")
        lines.append("  negative:")
        lines.append(f"    checkpoint: '{negative_checkpoint}'")
        lines.append(f"    quality: '{negative_quality}'")
    else:
        lines.append("  #negative:")
        lines.append("    #checkpoint: '  '")
        lines.append("    #quality: ' ,'")
    lines.append("    #realistic: ' realistic, photorealistic,'")

    if positive_meta:
        positive_checkpoint = positive_meta.get("checkpoint", " ").replace("'", "''")
        positive_quality = positive_meta.get("quality", " ").replace("'", "''")
        positive_anime = positive_meta.get("anime", "").replace("'", "''")
        lines.append("  positive:")
        lines.append(f"    checkpoint: '{positive_checkpoint}'")
        lines.append(f"    quality: '{positive_quality}'")
        lines.append(f"    anime: '{positive_anime}'")
    else:
        lines.append("  #positive:")
        lines.append("    #checkpoint: ' '")
        lines.append("    #quality: ' '")
        lines.append("    #anime: ''")
    lines.append("    #realistic: ' realistic, photorealistic,'")

    lines.append("  sampler_name:")
    for item in sampler:
        lines.append(f"  - {item}")
    lines.append("")
    return "\n".join(lines) + "\n"


def append_missing_entries(
    yml_path: str,
    missing_keys: List[str],
    metadata_cache: Dict[str, Dict[str, Any]],
    dry_run: bool = False,
) -> int:
    if not missing_keys:
        return 0
    if dry_run:
        for key in missing_keys:
            state = "메타 있음" if metadata_cache.get(key) else "메타 없음"
            print(f"    + 추가 예정: {key} ({state})")
        return len(missing_keys)

    with open(yml_path, "a", encoding="utf-8") as f:
        for key in missing_keys:
            f.write(render_new_entry_text(key, metadata_cache.get(key, {})))
    return len(missing_keys)


def sync_type(
    type_name: str,
    config: ConfigLoader,
    yaml_handler: YAMLHandler,
    dry_run: bool = False,
) -> Tuple[int, int]:
    print(f"\n{'=' * 80}")
    print(f"[{type_name}] 처리 시작")
    print(f"{'=' * 80}")

    data_dir = config.get_data_dir()
    yml_path = os.path.join(data_dir, type_name, "checkpoint", "checkpoint.yml")
    checkpoint_dir = config.get_checkpoint_models_dir(type_name)
    print(f"  checkpoint.yml 경로: {yml_path}")
    print(f"  checkpoint 폴더 경로: {checkpoint_dir}")
    if not os.path.exists(yml_path):
        print(f"  경고: checkpoint.yml 이 없습니다: {yml_path}")
        return 0, 0

    yml_data = yaml_handler.load(yml_path)
    if yml_data is None:
        print("  오류: checkpoint.yml 로드 실패")
        return 0, 0

    # 탐색 폴더 취합 (기본 Checkpoint 및 Diffusion Models 경로 추가)
    search_paths = [os.path.join(checkpoint_dir, type_name)]
    comfui_root = config.get_comfui_dir()
    search_paths.append(os.path.join(comfui_root, "models", "diffusion_models", type_name))
    search_paths.append(os.path.join(comfui_root, "models", "diffusion_models")) # 루트 폴더 포함
    
    file_map = {}
    readable_search_paths = 0
    try:
        for path in search_paths:
            if os.path.exists(path):
                if not os.path.isdir(path):
                    raise NotADirectoryError(path)
                # 접근 불가/열거 실패를 빈 결과로 오인해 YAML 전체를 백업하지 않도록 합니다.
                os.listdir(path)
                readable_search_paths += 1
                file_map.update(get_checkpoint_file_map(path))
    except Exception as e:
        print(f"  오류: checkpoint 폴더 검사 실패: {e}")
        print("  안전을 위해 checkpoint.yml 및 백업 파일을 변경하지 않습니다.")
        return 0, 0

    if readable_search_paths == 0:
        print("  오류: 검사할 checkpoint 폴더가 하나도 없습니다.")
        print("  안전을 위해 checkpoint.yml 및 백업 파일을 변경하지 않습니다.")
        return 0, 0

    file_map = dict(sorted(file_map.items()))

    backed_up_count, backed_up_keys = backup_entries_without_checkpoint_files(
        yml_path=yml_path,
        yml_data=yml_data,
        file_map=file_map,
        yaml_handler=yaml_handler,
        dry_run=dry_run,
    )

    existing_keys = {key for key in yml_data.keys() if key and key not in backed_up_keys}
    missing_keys = [key for key in file_map.keys() if key not in existing_keys]

    # 누락 키의 메타데이터만 즉시 추출 (헤더 직접 파싱, torch 미로드)
    missing_metadata = {
        key: extract_metadata_from_file(path)
        for key, path in file_map.items()
        if key in missing_keys
    }

    # 기존 키의 메타데이터는 정규화가 실제로 필요한 항목에만 지연 추출한다.
    metadata_cache: Dict[str, Dict[str, Any]] = {}

    def get_metadata(key: str) -> Dict[str, Any]:
        if key not in metadata_cache:
            path = file_map.get(key)
            metadata_cache[key] = extract_metadata_from_file(path) if path else {}
        return metadata_cache.get(key, {})

    print(f"  checkpoint 파일: {len(file_map)}개")
    print(f"  yml 키: {len(existing_keys)}개")
    print(f"  누락 키: {len(missing_keys)}개")

    added_count = append_missing_entries(
        yml_path=yml_path,
        missing_keys=missing_keys,
        metadata_cache=missing_metadata,
        dry_run=dry_run,
    )

    # 누락 항목을 파일에 추가했다면 저장 대상에 포함되도록 재로드한다.
    if added_count > 0 and not dry_run:
        yml_data = yaml_handler.load(yml_path)
        if yml_data is None:
            print("  오류: 추가 후 checkpoint.yml 재로드 실패")
            return added_count, 0

    normalized_count = 0
    for key, value in list(yml_data.items()):
        if key in backed_up_keys:
            continue
        if not isinstance(value, dict):
            continue

        if not should_mark_auto_skip(value.get("skip")):
            continue

        metadata = get_metadata(str(key))
        changes = normalize_entry(value, metadata)
        if changes > 0:
            value["skip"] = AUTO_SKIP
            normalized_count += 1
            print(f"    * 구조/메타 보정: {key}")

        yml_data[key] = reorder_entry_keys(value)

    # 실제 변경이 있는 경우에만 단 한 번 저장한다.
    if not dry_run and (added_count > 0 or normalized_count > 0):
        if yaml_handler.save(yml_path, yml_data):
            print(f"  [OK] 저장 완료: {yml_path}")
        else:
            print(f"  [ERROR] 저장 실패: {yml_path}")


    leading_empty_count = ensure_leading_empty_entries(
        yml_path=yml_path,
        leading_empty_entry=config.get("LEADING_EMPTY_ENTRY_CHECKPOINT", {}).get(
            type_name, ""
        ),
        count=config.get("LEADING_EMPTY_ENTRY_COUNT", 0),
        dry_run=dry_run,
    )
    if leading_empty_count > 0:
        print(f"  leading empty key add: {config.get('LEADING_EMPTY_ENTRY_COUNT', 0)}")


    if added_count == 0 and normalized_count == 0:
        print("  [OK] 변경할 항목이 없습니다.")
    else:
        print(f"  추가 키: {added_count}개")
        print(f"  구조/메타 보정: {normalized_count}개")
        if dry_run:
            print("  dry-run 이므로 저장하지 않았습니다.")

    return added_count, normalized_count


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="checkpoint.yml missing key add + metadata fill + ordering"
    )
    parser.add_argument("--type", dest="type_names", action="append")
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args()


def main() -> int:
    configure_console_encoding()
    args = parse_args()
    config = ConfigLoader()
    yaml_handler = YAMLHandler(allow_duplicate_keys=True)
    type_names = args.type_names or config.get_types()

    print("=" * 80)
    print("checkpoint.yml 통합 동기화")
    print("=" * 80)
    print(f"처리 타입: {', '.join(type_names)}")
    if args.dry_run:
        print("모드: dry-run")

    total_added = 0
    total_normalized = 0
    for type_name in type_names:
        added_count, normalized_count = sync_type(
            type_name=type_name,
            config=config,
            yaml_handler=yaml_handler,
            dry_run=args.dry_run,
        )
        total_added += added_count
        total_normalized += normalized_count

    print(f"\n{'=' * 80}")
    print("완료")
    print(f"{'=' * 80}")
    print(f"추가 키: {total_added}개")
    print(f"구조/메타 보정: {total_normalized}개")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
