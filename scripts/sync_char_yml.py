# -*- coding: utf-8 -*-
"""char.yml sync pipeline."""
import argparse
import copy
import os
from io import StringIO
import sys
from typing import Any, Dict, List, Optional, Set, Tuple

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap


script_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if script_dir not in sys.path:
    sys.path.insert(0, script_dir)

from scripts.split_positive_tags_char import process_char_yml
from utils import ConfigLoader, SafeTensorsReader, TagProcessor, YAMLHandler


AUTO_SKIP = "auto"
DEFAULT_TEMPLATE = {
    "skip": False,
    "weight": 3,
    "positive": {
        "char": " ",
        "dress": "{   |8::__dress_set/dress_set__},",
    },
}
DEFAULT_LEADING_EMPTY_ENTRY = (
    "'': # 3\n"
    "  weight: 3\n"
    "#   favorites: 1\n"
    "  skip: 1\n"
    "  positive:\n"
    "    char: ' , '\n"
    "    dress: '{   |8::__dress_set/dress_set__},'\n"
    "  # strength_clip: 1\n"
    "  # strength_model:\n"
    "    # - 0.5\n"
    "    # - 0.75\n"
)
DEFAULT_LEADING_EMPTY_ENTRY_COUNT = 8


def get_type_config_value(
    config: ConfigLoader,
    key: str,
    type_name: str,
    default: Any,
) -> Any:
    values = config.get(key, {})
    if isinstance(values, dict):
        return values.get(type_name, default)
    return default


def parse_leading_entry_template(text: str) -> Dict[str, Any]:
    """LEADING_EMPTY_ENTRY YAML 블록에서 빈 키 항목을 템플릿으로 읽습니다."""
    if not text:
        raise ValueError("LEADING_EMPTY_ENTRY 설정이 비어 있습니다.")
    parsed = YAML().load(text)
    if not isinstance(parsed, dict) or "" not in parsed or not isinstance(parsed[""], dict):
        raise ValueError("LEADING_EMPTY_ENTRY에는 빈 문자열 키('')의 매핑이 필요합니다.")
    return parsed[""]


def render_entry_from_template(key: str, entry: Dict[str, Any]) -> str:
    root = CommentedMap()
    root[key] = entry
    stream = StringIO()
    yaml = YAML()
    yaml.indent(mapping=2, sequence=4, offset=2)
    yaml.dump(root, stream)
    return stream.getvalue()


def configure_console_encoding() -> None:
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if stream and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def load_existing_keys(yml_path: str) -> Set[str]:
    """char.yml 의 최상위 키를 텍스트 스캔으로 빠르게 수집합니다.

    전체 YAML 파싱(PyYAML) 대신 들여쓰기 0의 라인만 읽어 키를 추출하므로,
    8MB 이상 대용량 파일에서도 수십 ms 안에 끝납니다.
    """
    keys: Set[str] = set()
    with open(yml_path, "r", encoding="utf-8") as f:
        for line in f:
            if not line or line[:1] in (" ", "\t"):
                continue
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or stripped.startswith("- "):
                continue
            if ":" not in stripped:
                continue
            key = stripped.split(":", 1)[0].strip().strip("'\"")
            if key:
                keys.add(key)
    return keys


def backup_entries_without_safetensors(
    yml_path: str,
    existing_keys: Set[str],
    safetensors_keys: Set[str],
    dry_run: bool = False,
) -> int:
    """실제 safetensors 파일이 없는 최상위 YAML 항목을 char.yml.bak으로 이동합니다.

    백업 파일을 먼저 저장하고 성공한 경우에만 원본에서 항목을 제거합니다.
    따라서 백업 기록 실패 시 원본 char.yml은 변경되지 않습니다.
    """
    # 빈 키는 기본 템플릿 항목일 수 있으므로 이동 대상에서 제외합니다.
    obsolete_keys = sorted(key for key in existing_keys - safetensors_keys if key)
    if not obsolete_keys:
        print("  백업 대상 없음")
        return 0

    backup_path = yml_path + ".bak"
    yaml_handler = YAMLHandler(allow_duplicate_keys=True)
    source_data = yaml_handler.load(yml_path)
    if not isinstance(source_data, dict):
        print("  오류: 원본 char.yml이 YAML 매핑 형식이 아니므로 백업을 중단합니다.")
        return 0

    backup_data = {}
    if os.path.exists(backup_path):
        backup_data = yaml_handler.load(backup_path)
        if not isinstance(backup_data, dict):
            print(f"  오류: 기존 백업 파일을 읽을 수 없어 이동을 중단합니다: {backup_path}")
            return 0

    movable_keys = [key for key in obsolete_keys if key in source_data]
    if not movable_keys:
        return 0

    for key in movable_keys:
        print(f"    - 백업 대상: {key}")

    if dry_run:
        return len(movable_keys)

    # 기존 백업 항목은 덮어쓰지 않습니다. 원본에만 있는 항목만 추가합니다.
    for key in movable_keys:
        if key not in backup_data:
            backup_data[key] = source_data[key]

    # 백업 저장 성공 확인 후 원본에서 제거합니다.
    if not yaml_handler.save(backup_path, backup_data):
        print(f"  오류: 백업 저장 실패. 원본은 유지했습니다: {backup_path}")
        return 0

    for key in movable_keys:
        del source_data[key]

    if not yaml_handler.save(yml_path, source_data):
        print("  오류: 백업은 저장했지만 원본 char.yml 저장에 실패했습니다.")
        print(f"  백업 파일을 확인하세요: {backup_path}")
        return 0

    print(f"  백업 완료: {len(movable_keys)}개 -> {backup_path}")
    return len(movable_keys)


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


def build_initial_values(
    file_path: str,
    excluded_tags: List[str],
    dress_tags: List[str],
    max_tags: int,
    template: Dict[str, Any],
    dress_template: str,
    default_dress_value: str,
) -> Tuple[str, str]:
    tag_frequency = SafeTensorsReader.extract_ss_tag_frequency(file_path)
    if not tag_frequency:
        return (
            template["positive"]["char"].strip(),
            dress_template.replace("$1", default_dress_value),
        )

    sorted_tags = TagProcessor.process_tag_frequency(
        tag_frequency,
        max_tags=max_tags,
        excluded_tags=excluded_tags,
        dress_tags=dress_tags,
    )

    dress_tag_list = (
        TagProcessor.extract_dress_tags_from_tag_frequency(tag_frequency, dress_tags)
        if dress_tags
        else []
    )

    if sorted_tags:
        filtered_char, _ = TagProcessor.remove_excluded_tags_from_string(
            sorted_tags,
            excluded_tags=[],
            dress_tags=None,
        )
        char_value = filtered_char if filtered_char and filtered_char.strip() else sorted_tags
    else:
        char_value = template["positive"]["char"].strip()

    dress_value = dress_template.replace(
        "$1",
        ", ".join(dress_tag_list) if dress_tag_list else default_dress_value,
    )

    return char_value, dress_value


def append_missing_entries(
    yml_path: str,
    missing_keys: List[str],
    key_to_file: Dict[str, str],
    excluded_tags: List[str],
    dress_tags: List[str],
    max_tags: int,
    template: Dict[str, Any],
    dress_template: str,
    default_dress_value: str,
    dry_run: bool = False,
) -> int:
    if not missing_keys:
        return 0

    if dry_run:
        for key in missing_keys:
            print(f"    + 추가 예정: {key}")
        return len(missing_keys)

    with open(yml_path, "a", encoding="utf-8") as f:
        for key in missing_keys:
            char_value, dress_value = build_initial_values(
                key_to_file[key],
                excluded_tags,
                dress_tags,
                max_tags,
                template,
                dress_template,
                default_dress_value,
            )
            entry = copy.deepcopy(template)
            entry["skip"] = AUTO_SKIP
            positive = entry.setdefault("positive", {})
            positive["char"] = char_value
            positive["dress"] = dress_value
            f.write(render_entry_from_template(key, entry))

    return len(missing_keys)


def reorder_entry_keys(
    entry: Dict[str, Any],
    default_weight: int,
) -> Optional[CommentedMap]:
    # 이미 원하는 순서(weight -> [favorites] -> skip -> 나머지)이면 재정렬 불필요.
    current = list(entry.keys())
    desired = ["weight"]
    if "favorites" in entry:
        desired.append("favorites")
    desired.append("skip")
    desired += [k for k in current if k not in desired]
    if current == desired:
        return None

    reordered = CommentedMap()
    reordered["weight"] = entry.get("weight", default_weight)
    if "favorites" in entry:
        reordered["favorites"] = entry["favorites"]
    reordered["skip"] = entry.get("skip", False)

    for key, value in entry.items():
        if key in {"weight", "favorites", "skip"}:
            continue
        reordered[key] = value

    return reordered


def reorder_main_entries(
    yml_path: str,
    default_weight: int,
    dry_run: bool = False,
    yml_data: Optional[Dict[str, Any]] = None,
) -> int:
    yaml_handler = YAMLHandler(allow_duplicate_keys=True)
    if yml_data is None:
        yml_data = yaml_handler.load(yml_path)
    if yml_data is None:
        return 0

    reordered_count = 0
    for key, value in list(yml_data.items()):
        if not isinstance(value, dict):
            continue
        new_entry = reorder_entry_keys(value, default_weight)
        if new_entry is None:
            continue
        yml_data[key] = new_entry
        reordered_count += 1

    return reordered_count


def ensure_leading_empty_entries(
    yml_path: str,
    leading_empty_entry: str,
    count: int,
    dry_run: bool = False,
) -> int:
    if count <= 0:
        return 0

    try:
        with open(yml_path, "r", encoding="utf-8") as f:
            lines = f.readlines()
    except Exception:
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
    remainder = "".join(lines[current:]).lstrip("\r\n")
    new_content = desired_prefix + remainder
    original_content = "".join(lines)

    if original_content == new_content:
        return 0

    if dry_run:
        return max(count, existing_count)

    import tempfile
    import os
    import shutil
    
    # 임시 파일을 같은 디렉토리에 생성
    with tempfile.NamedTemporaryFile(
        mode='w',
        encoding='utf-8',
        dir=os.path.dirname(yml_path),
        delete=False,
        suffix='.tmp'
    ) as temp_file:
        temp_file.write(new_content)
        temp_path = temp_file.name
    
    # 임시 파일을 원본 파일로 atomic하게 교체
    try:
        os.replace(temp_path, yml_path)
    except PermissionError:
        # Windows에서 파일이 열려있을 경우, 수동으로 복사 후 삭제
        shutil.copy2(temp_path, yml_path)
        os.remove(temp_path)

    return max(count, existing_count)


def mark_auto_skip_entries(
    yml_path: str,
    target_keys: List[str],
    dry_run: bool = False,
    yml_data: Optional[Dict[str, Any]] = None,
) -> int:
    if not target_keys:
        return 0

    yaml_handler = YAMLHandler(allow_duplicate_keys=True)
    if yml_data is None:
        yml_data = yaml_handler.load(yml_path)
    if yml_data is None:
        return 0

    marked = 0
    for key in target_keys:
        value = yml_data.get(key)
        if not isinstance(value, dict):
            continue
        if should_mark_auto_skip(value.get("skip")):
            value["skip"] = AUTO_SKIP
            marked += 1

    return marked


def sync_type(
    type_name: str,
    comfui_dir: str,
    data_dir: str,
    excluded_tags: List[str],
    dress_tags: List[str],
    char_feature_tags: List[str],
    max_tags: int,
    template: Dict[str, Any],
    dress_template: str,
    default_dress_value: str,
    leading_empty_entry: str,
    leading_empty_entry_count: int,
    dry_run: bool = False,
) -> Tuple[int, int]:
    print(f"\n{'=' * 80}")
    print(f"[{type_name}] 처리 시작")
    print(f"{'=' * 80}")

    folder_path = os.path.join(comfui_dir, "models", "loras", type_name, "char")
    yml_path = os.path.join(data_dir, type_name, "lora", "char.yml")

    if not os.path.exists(folder_path):
        print(f"  경고: char 폴더가 없습니다: {folder_path}")
        return 0, 0
    if not os.path.exists(yml_path):
        print(f"  경고: char.yml 이 없습니다: {yml_path}")
        return 0, 0

    try:
        existing_keys = load_existing_keys(yml_path)
    except Exception as e:
        print(f"  오류: char.yml 읽기 실패: {e}")
        print("  힌트: 먼저 _fix_yaml_quotes.cmd 를 실행해 주세요")
        return 0, 0

    # 폴더 접근/열거가 실패한 경우 빈 목록으로 오인해 YAML 전체를 백업하지 않도록
    # 먼저 디렉터리 열거 가능 여부를 확인합니다.
    try:
        if not os.path.isdir(folder_path):
            raise NotADirectoryError(folder_path)
        os.listdir(folder_path)
        safetensors_keys, key_to_file = SafeTensorsReader.get_keys_from_folder(folder_path)
    except Exception as e:
        print(f"  오류: safetensors 폴더 검사 실패: {e}")
        print("  안전을 위해 char.yml 및 백업 파일을 변경하지 않습니다.")
        return 0, 0

    obsolete_keys = existing_keys - safetensors_keys
    print(f"  safetensors 키: {len(safetensors_keys)}개")
    print(f"  yml 키: {len(existing_keys)}개")
    print(f"  safetensors 파일 없는 키: {len([key for key in obsolete_keys if key])}개")

    backed_up_count = backup_entries_without_safetensors(
        yml_path=yml_path,
        existing_keys=existing_keys,
        safetensors_keys=safetensors_keys,
        dry_run=dry_run,
    )

    # 백업 처리 후 원본 YAML의 키를 다시 읽어 새 파일 키만 추가합니다.
    if not dry_run and backed_up_count > 0:
        try:
            existing_keys = load_existing_keys(yml_path)
        except Exception as e:
            print(f"  오류: 백업 후 char.yml 재검사 실패: {e}")
            return 0, 0

    missing_keys = sorted(safetensors_keys - existing_keys)
    print(f"  누락 키: {len(missing_keys)}개")

    added_count = append_missing_entries(
        yml_path=yml_path,
        missing_keys=missing_keys,
        key_to_file=key_to_file,
        excluded_tags=excluded_tags,
        dress_tags=dress_tags,
        max_tags=max_tags,
        template=template,
        dress_template=dress_template,
        default_dress_value=default_dress_value,
        dry_run=dry_run,
    )
    if added_count > 0:
        print(f"  추가 {'예정' if dry_run else '완료'}: {added_count}개")

    # char.yml 을 한 번만 로드하고 이후 후처리(분리/auto-skip/정렬)에 공유한다.
    yaml_handler = YAMLHandler(allow_duplicate_keys=True)
    yml_data = yaml_handler.load(yml_path)
    if yml_data is None:
        print("  경고: char.yml 로드 실패")
        return added_count, 0

    changed_entries, _, changed_keys = process_char_yml(
        yml_path=yml_path,
        excluded_tags=excluded_tags,
        dress_tags=dress_tags,
        char_feature_tags=char_feature_tags,
        mark_auto_skip=True,
        dry_run=dry_run,
        yml_data=yml_data,
        save=False,
    )

    target_keys = [key for key in changed_keys if key not in missing_keys]
    auto_skip_count = mark_auto_skip_entries(
        yml_path=yml_path,
        target_keys=target_keys,
        dry_run=dry_run,
        yml_data=yml_data,
    )
    for key in missing_keys:
        entry = yml_data.get(key)
        if isinstance(entry, dict):
            entry["skip"] = AUTO_SKIP

    reordered_count = reorder_main_entries(
        yml_path=yml_path,
        default_weight=template["weight"],
        dry_run=dry_run,
        yml_data=yml_data,
    )

    # 실제 변경이 있는 경우에만 단 한 번 저장한다.
    if (changed_entries or auto_skip_count or reordered_count) and not dry_run:
        yaml_handler.save(yml_path, yml_data)

    leading_empty_count = ensure_leading_empty_entries(
        yml_path=yml_path,
        leading_empty_entry=leading_empty_entry,
        count=leading_empty_entry_count,
        dry_run=dry_run,
    )

    if changed_entries == 0:
        print("  [OK] 후처리 변경 없음")
    else:
        print(f"  후처리 변경: {changed_entries}개")
    if auto_skip_count > 0:
        print(f"  skip:auto 설정: {auto_skip_count}개")
    if reordered_count > 0:
        print(f"  key 순서 정리: {reordered_count}개")

    if leading_empty_count > 0:
        print(f"  leading empty key add: {leading_empty_entry_count}")

    return added_count, changed_entries


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="char.yml missing key add + tag cleanup + auto skip marking"
    )
    parser.add_argument("--type", dest="type_names", action="append")
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args()


def main() -> int:
    configure_console_encoding()
    args = parse_args()
    config = ConfigLoader()

    comfui_dir = config.get_comfui_dir()
    data_dir = config.get_data_dir()
    type_names = args.type_names or config.get_types()
    excluded_tags = config.get_char_excluded_tags()
    dress_tags = config.get_char_dress_tags()
    char_feature_tags = config.get_char_feature_tags()
    max_tags = config.get_max_tags("lora")

    print("=" * 80)
    print("char.yml 통합 동기화")
    print("=" * 80)
    print(f"처리 타입: {', '.join(type_names)}")
    print(f"excluded_tags: {len(excluded_tags)}개")
    print(f"dress_tags: {len(dress_tags)}개")
    print(f"char_feature_tags: {len(char_feature_tags)}개")
    if args.dry_run:
        print("모드: dry-run")

    total_added = 0
    total_changed = 0
    for type_name in type_names:
        leading_empty_entry = get_type_config_value(
            config,
            "LEADING_EMPTY_ENTRY",
            type_name,
            DEFAULT_LEADING_EMPTY_ENTRY,
        )
        try:
            template = parse_leading_entry_template(leading_empty_entry)
        except Exception as e:
            print(f"  오류: [{type_name}] LEADING_EMPTY_ENTRY 설정을 읽을 수 없습니다: {e}")
            continue
        default_dress_template = config.get(
            "TEMPLATE_DRESS_defult",
            template["positive"]["dress"],
        )
        default_dress_value = config.get("TEMPLATE_DRESS_defult_value", "")
        added_count, changed_count = sync_type(
            type_name=type_name,
            comfui_dir=comfui_dir,
            data_dir=data_dir,
            excluded_tags=excluded_tags,
            dress_tags=dress_tags,
            char_feature_tags=char_feature_tags,
            max_tags=max_tags,
            template=template,
            dress_template=get_type_config_value(
                config,
                "TEMPLATE_DRESS",
                type_name,
                default_dress_template,
            ),
            default_dress_value=default_dress_value,
            leading_empty_entry=leading_empty_entry,
            leading_empty_entry_count=config.get(
                "LEADING_EMPTY_ENTRY_COUNT",
                DEFAULT_LEADING_EMPTY_ENTRY_COUNT,
            ),
            dry_run=args.dry_run,
        )
        total_added += added_count
        total_changed += changed_count

    print(f"\n{'=' * 80}")
    print("완료")
    print(f"{'=' * 80}")
    print(f"추가 키: {total_added}개")
    print(f"후처리 변경: {total_changed}개")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
