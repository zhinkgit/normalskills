#!/usr/bin/env python3
"""
Anki 制卡工具 - 通过 AnkiConnect 推送 Obsidian 卡片草稿、读取答错数据供弱项分析
"""

import argparse
import html
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

SKILL_NAME = "anki"
SKILL_DIR = Path(__file__).parent.parent
DEFAULT_CONFIG_PATH = Path.home() / ".normalskills" / "config.json"
EXAMPLE_PATH = SKILL_DIR / "config.example.json"
TEMPLATES_DIR = SKILL_DIR / "templates"
MODEL_FIELDS = {"basic": ["正面", "背面"], "cloze": ["文字", "背面额外"]}
MODEL_TEMPLATE_NAMES = {"basic": "卡片 1", "cloze": "填空"}
REQUIRED_CONFIG_KEYS = ("anki_url", "root_deck", "sub_decks", "basic_model", "cloze_model")
FLAT_ANKI_KEYS = set(REQUIRED_CONFIG_KEYS) | {"draft_dir", "weak_dir", "auto_sync"}

FRONTMATTER_RE = re.compile(r"\A(?:\ufeff)?---\r?\n(.*?)\r?\n---(?:\r?\n|\Z)", re.S)
CARD_HEADING_RE = re.compile(r"^##\s+(.+?)\s*$")
FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
BOLD_RE = re.compile(r"\*\*([^*]+)\*\*")
TEMPLATE_FIELD_RE = re.compile(r"\{\{(cloze:)?(FIELD0|FIELD1)\}\}")
CLOZE_MARK = "{{c"


class AnkiError(Exception):
    pass


def _load_json_no_dupes(path):
    def _reject_dupes(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise AnkiError(f"配置文件存在重复键 {key!r}：{path}")
            obj[key] = value
        return obj

    try:
        raw = path.read_text(encoding="utf-8-sig")
    except OSError as e:
        raise AnkiError(f"无法读取配置文件 {path}：{e}") from None
    try:
        data = json.loads(raw, object_pairs_hook=_reject_dupes)
    except json.JSONDecodeError as e:
        raise AnkiError(f"配置文件 JSON 格式错误（{path}）：{e}") from None
    if not isinstance(data, dict):
        raise AnkiError(f"配置文件顶层必须是 JSON 对象：{path}")
    return data


def resolve_config_path(cli_config=None):
    if cli_config:
        return Path(cli_config).expanduser(), "cli"
    env_path = os.environ.get("NORMALSKILLS_CONFIG", "").strip()
    if env_path:
        return Path(env_path).expanduser(), "env"
    return DEFAULT_CONFIG_PATH, "default"


def load_config(cli_config=None):
    config_path, source = resolve_config_path(cli_config)
    if not config_path.is_file():
        raise AnkiError(
            f"未找到配置文件：{config_path}。"
            f"请将 {EXAMPLE_PATH.name} 中的 \"{SKILL_NAME}\" 配置段合并到 ~/.normalskills/config.json，"
            "或通过 NORMALSKILLS_CONFIG / --config 指定配置文件"
        )

    data = _load_json_no_dupes(config_path)
    if SKILL_NAME in data:
        section = data[SKILL_NAME]
        if not isinstance(section, dict):
            raise AnkiError(f"配置文件 {config_path} 中的 \"{SKILL_NAME}\" 段必须是对象")
        config = dict(section)
    elif source == "cli" and any(k in data for k in FLAT_ANKI_KEYS):
        config = dict(data)
    else:
        raise AnkiError(
            f"配置文件 {config_path} 缺少 \"{SKILL_NAME}\" 配置段。"
            f"请参考 {EXAMPLE_PATH.name} 在 ~/.normalskills/config.json 中补充 \"{SKILL_NAME}\" 段"
        )

    missing = [key for key in REQUIRED_CONFIG_KEYS if key not in config or config[key] in (None, "")]
    if missing:
        raise AnkiError(f"配置文件 {config_path} 的 \"{SKILL_NAME}\" 段缺少必填字段：{', '.join(missing)}")
    if not isinstance(config["sub_decks"], list):
        raise AnkiError(f"配置文件 {config_path} 的 \"{SKILL_NAME}.sub_decks\" 必须是数组")
    if config["basic_model"] == config["cloze_model"]:
        raise AnkiError(
            f"配置文件 {config_path} 的 \"{SKILL_NAME}.basic_model\" 与 \"cloze_model\" 不能相同（当前均为 {config['basic_model']!r}）"
        )

    config["_config_path"] = str(config_path)
    config["_config_source"] = source
    return config


def invoke(config, action, timeout=30, **params):
    payload = json.dumps({"action": action, "version": 6, "params": params}).encode("utf-8")
    request = urllib.request.Request(config["anki_url"], payload)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            reply = json.load(response)
    except urllib.error.URLError as e:
        raise AnkiError(f"无法连接 AnkiConnect（{config['anki_url']}）：{e.reason}。请先打开 Anki")
    if reply.get("error") is not None:
        raise AnkiError(f"{action} 失败：{reply['error']}")
    return reply["result"]


def print_json(data):
    print(json.dumps(data, ensure_ascii=False, indent=2))


# ---------- 草稿解析 ----------

def unquote(value):
    return value.strip().strip("\"'")


def parse_frontmatter(text):
    match = FRONTMATTER_RE.match(text)
    if not match:
        return {}, text
    meta, last_key = {}, None
    for line in match.group(1).splitlines():
        item = re.match(r"^\s*-\s+(.*)$", line)
        if item and isinstance(meta.get(last_key), list):
            meta[last_key].append(unquote(item.group(1)))
            continue
        key, sep, value = line.partition(":")
        if not sep:
            continue
        last_key, value = key.strip(), value.strip()
        if not value:
            meta[last_key] = []
        elif value.startswith("[") and value.endswith("]"):
            meta[last_key] = [unquote(v) for v in value[1:-1].split(",") if v.strip()]
        else:
            meta[last_key] = unquote(value)
    return meta, text[match.end():]


def parse_cards(body):
    cards = []
    current_front = None
    current_lines = []
    fence_char = None
    fence_len = 0

    for line in body.splitlines():
        fence_match = FENCE_RE.match(line)
        if fence_match:
            token = fence_match.group(1)
            if fence_char is None:
                fence_char, fence_len = token[0], len(token)
            elif token[0] == fence_char and len(token) >= fence_len and line.strip() == token:
                fence_char, fence_len = None, 0

        if fence_char is None:
            heading_match = CARD_HEADING_RE.match(line)
            if heading_match:
                if current_front is not None:
                    cards.append({"front": current_front, "back": "\n".join(current_lines).strip()})
                current_front = heading_match.group(1)
                current_lines = []
                continue

        if current_front is not None:
            current_lines.append(line)

    if current_front is not None:
        cards.append({"front": current_front, "back": "\n".join(current_lines).strip()})
    return cards


def source_name(source):
    if not isinstance(source, str):
        return ""
    name = source.strip()
    if not name:
        return ""
    if name.startswith("[[") and name.endswith("]]"):
        name = name[2:-2]
    return name.split("|")[0].strip()


def normalize_tags(raw_tags):
    if isinstance(raw_tags, str):
        items = [raw_tags]
    elif isinstance(raw_tags, list):
        items = raw_tags
    else:
        items = []
    tags = []
    seen = set()
    for raw in items:
        if not isinstance(raw, str):
            continue
        cleaned = raw.strip().replace(" ", "_")
        if not cleaned:
            continue
        key = cleaned.casefold()
        if key not in seen:
            seen.add(key)
            tags.append(cleaned)
    if "obsidian" not in seen:
        tags.append("obsidian")
    return tags


def mark_pushed(path, text):
    stamp = f"status: 已推送 {date.today().isoformat()}"
    match = FRONTMATTER_RE.match(text)
    if not match:
        return
    frontmatter = match.group(1)
    if re.search(r"^status:.*$", frontmatter, re.M):
        frontmatter = re.sub(r"^status:.*$", lambda _: stamp, frontmatter, count=1, flags=re.M)
    else:
        frontmatter = frontmatter + "\n" + stamp
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text[:match.start(1)] + frontmatter + text[match.end(1):])


# ---------- Markdown / HTML 转换 ----------

def inline_html(text):
    escaped = html.escape(text, quote=False)
    placeholders = []
    out = []
    pos = 0
    length = len(escaped)

    while pos < length:
        tick_start = escaped.find("`", pos)
        if tick_start == -1:
            out.append(escaped[pos:])
            break

        if tick_start > pos:
            out.append(escaped[pos:tick_start])

        tick_end = tick_start
        while tick_end < length and escaped[tick_end] == "`":
            tick_end += 1
        n_ticks = tick_end - tick_start

        # 按 CommonMark 规则寻找下一段长度恰好等于 n_ticks 的反引号分隔符
        search = tick_end
        close_start = -1
        while search < length:
            idx = escaped.find("`", search)
            if idx == -1:
                break
            run_end = idx
            while run_end < length and escaped[run_end] == "`":
                run_end += 1
            if run_end - idx == n_ticks:
                close_start = idx
                close_end = run_end
                break
            search = run_end

        if close_start == -1:
            out.append(escaped[tick_start:tick_end])
            pos = tick_end
        else:
            code = escaped[tick_end:close_start]
            if len(code) >= 2 and code.startswith(" ") and code.endswith(" ") and code.strip():
                code = code[1:-1]
            token = f"\x00ANKICODE{len(placeholders)}\x00"
            placeholders.append((token, f"<code>{code}</code>"))
            out.append(token)
            pos = close_end

    rendered = BOLD_RE.sub(r"<b>\1</b>", "".join(out))
    for token, replacement in placeholders:
        rendered = rendered.replace(token, replacement)
    return rendered


def markdown_to_html(text):
    parts, in_code, in_list = [], False, False
    for line in text.splitlines():
        if line.strip().startswith("```"):
            if in_list:
                parts.append("</ul>")
                in_list = False
            parts.append("</pre>" if in_code else "<pre>")
            in_code = not in_code
            continue
        if in_code:
            parts.append(html.escape(line, quote=False) + "\n")
            continue
        item = re.match(r"^\s*[-*]\s+(.*)$", line)
        if item:
            if not in_list:
                parts.append("<ul>")
                in_list = True
            parts.append(f"<li>{inline_html(item.group(1))}</li>")
            continue
        if in_list:
            parts.append("</ul>")
            in_list = False
        parts.append(inline_html(line) + "<br>")
    if in_list:
        parts.append("</ul>")
    if in_code:
        parts.append("</pre>")
    result = "".join(parts)
    while result.endswith("<br>"):
        result = result[:-4]
    return result


def html_to_text(value):
    value = re.sub(r"<br\s*/?>|</li>|</div>|</p>", "\n", value, flags=re.I)
    value = re.sub(r"<[^>]+>", "", value)
    lines = [line.strip() for line in html.unescape(value).splitlines()]
    return "\n".join(line for line in lines if line)


# ---------- 子命令 ----------

def model_fields(config, model):
    return invoke(config, "modelFieldNames", modelName=model)


def first_field(fields):
    return min(fields.values(), key=lambda f: f["order"])["value"]


def second_field(fields):
    ordered = sorted(fields.values(), key=lambda f: f["order"])
    return ordered[1]["value"] if len(ordered) > 1 else ""


def extract_cloze_fields(model_templates):
    bound = []
    for tpl in model_templates.values():
        front = tpl.get("Front", "") if isinstance(tpl, dict) else ""
        for expr in re.findall(r"\{\{[^}]*cloze:([^}]+)\}\}", front):
            bound.append(expr.split(":")[-1].strip())
    return bound


def cmd_check(config, args):
    version = invoke(config, "version")
    decks = invoke(config, "deckNames")
    model_names = invoke(config, "modelNames")
    models = {}
    for key in ("basic_model", "cloze_model"):
        name = config[key]
        if name in model_names:
            models[key] = {"name": name, "fields": model_fields(config, name)}
        else:
            print(f"[WARN] 笔记类型不存在：{name}（配置项 {key}）")
            models[key] = {"name": name, "fields": None}
    print_json({
        "config_path": config.get("_config_path"),
        "anki_connect_version": version,
        "decks": decks,
        "models": models,
    })


def render_template(kind, side, fields):
    meta = (TEMPLATES_DIR / "meta.html").read_text(encoding="utf-8").strip()
    text = (TEMPLATES_DIR / f"{kind}-{side}.html").read_text(encoding="utf-8")
    text = text.replace("{{META}}", meta)
    mapping = {"FIELD0": fields[0], "FIELD1": fields[1]}

    def _replace_field(match):
        prefix = match.group(1) or ""
        return "{{" + prefix + mapping[match.group(2)] + "}}"

    return TEMPLATE_FIELD_RE.sub(_replace_field, text)


def validate_existing_model(config, kind, name):
    fields = model_fields(config, name)
    if len(fields) < 2:
        raise AnkiError(f"笔记类型 {name} 字段少于 2 个（当前：{fields}），无法安全匹配")
    existing_templates = invoke(config, "modelTemplates", modelName=name)
    if not existing_templates:
        raise AnkiError(f"笔记类型 {name} 没有可用模板")
    cloze_fields = extract_cloze_fields(existing_templates)
    looks_cloze = bool(cloze_fields)
    expect_cloze = kind == "cloze"
    if looks_cloze != expect_cloze:
        actual_type = "填空(Cloze)" if looks_cloze else "普通问答(Basic)"
        expected_type = "填空(Cloze)" if expect_cloze else "普通问答(Basic)"
        raise AnkiError(
            f"笔记类型 {name} 的实际类型为 {actual_type}，与配置的 {kind}_model（预期 {expected_type}）不匹配，已中止以防覆盖"
        )
    if expect_cloze and any(field != fields[0] for field in cloze_fields):
        raise AnkiError(
            f"笔记类型 {name} 的现有填空模板绑定字段为 {cloze_fields}，"
            f"与第 1 个字段 {fields[0]!r} 不一致，已中止以防改绑错误字段"
        )
    return fields, existing_templates


def cmd_setup(config, args):
    if config["basic_model"] == config["cloze_model"]:
        raise AnkiError(f"basic_model 与 cloze_model 不能相同（当前均为 {config['basic_model']!r}）")
    css = (TEMPLATES_DIR / "card.css").read_text(encoding="utf-8")
    existing = invoke(config, "modelNames")

    # 预检所有目标笔记类型后再执行任何写操作，避免部分更新
    plan = []
    for kind in ("basic", "cloze"):
        name = config[f"{kind}_model"]
        if name in existing:
            fields, existing_templates = validate_existing_model(config, kind, name)
            template_name = next(iter(existing_templates))
            plan.append(("existing", kind, name, fields, template_name))
        else:
            plan.append(("create", kind, name, MODEL_FIELDS[kind], MODEL_TEMPLATE_NAMES[kind]))

    for mode, kind, name, fields, template_name in plan:
        if mode == "existing":
            if not args.update:
                print(
                    f"[INFO] 笔记类型已存在并校验通过：{name}（字段：{fields[0]} / {fields[1]}，模板：{template_name}）；"
                    "默认不覆盖，如需更新模板与样式请显式运行 setup --update"
                )
                continue
            templates = {"Front": render_template(kind, "front", fields), "Back": render_template(kind, "back", fields)}
            print(f"[INFO] 正在更新笔记类型 {name} 的模板「{template_name}」与整套样式（字段映射：{fields[0]} -> 正面，{fields[1]} -> 背面）")
            invoke(config, "updateModelTemplates", model={"name": name, "templates": {template_name: templates}})
            try:
                invoke(config, "updateModelStyling", model={"name": name, "css": css})
            except AnkiError as e:
                raise AnkiError(f"模板已更新，但样式更新失败（{name}）：{e}。请修复后重新运行 setup --update")
            print(f"[INFO] 已更新笔记类型模板与样式：{name}")
        else:
            invoke(
                config,
                "createModel",
                modelName=name,
                inOrderFields=fields,
                css=css,
                isCloze=kind == "cloze",
                cardTemplates=[{
                    "Name": template_name,
                    "Front": render_template(kind, "front", fields),
                    "Back": render_template(kind, "back", fields),
                }],
            )
            print(f"[INFO] 已创建笔记类型：{name}")


def cmd_config(config, args):
    data = {k: v for k, v in config.items() if not k.startswith("_")}
    data["config_path"] = config.get("_config_path")
    data["config_source"] = config.get("_config_source")
    data["deck_choices"] = [f"{config['root_deck']}::{sub}" for sub in config["sub_decks"]]
    print_json(data)


def cmd_list(config, args):
    deck = args.deck or config["root_deck"]
    note_ids = invoke(config, "findNotes", query=f'deck:"{deck}"')
    notes = invoke(config, "notesInfo", notes=note_ids) if note_ids else []
    fronts = [html_to_text(first_field(note["fields"])) for note in notes]
    print_json({"deck": deck, "count": len(fronts), "fronts": fronts})


def build_note(card, deck, tags, source, field_names):
    is_cloze = CLOZE_MARK in card["front"]
    model = "cloze" if is_cloze else "basic"
    back = markdown_to_html(card["back"])
    if source:
        separator = "<br>" if back.endswith(("</ul>", "</pre>")) else "<br><br>"
        back = (back + separator if back else "") + f"<small>来源：{html.escape(source, quote=False)}</small>"
    front_field, back_field = field_names[model][0], field_names[model][1]
    return {
        "model": model,
        "front_text": card["front"],
        "note": {
            "deckName": deck,
            "fields": {front_field: inline_html(card["front"]), back_field: back},
            "tags": tags,
            "options": {"allowDuplicate": False},
        },
    }


def cmd_push(config, args):
    path = Path(args.file)
    if not path.is_file():
        raise AnkiError(f"草稿文件不存在：{path}")
    with open(path, encoding="utf-8", newline="") as f:
        text = f.read()
    meta, body = parse_frontmatter(text)

    deck = args.deck or (meta.get("deck") if isinstance(meta.get("deck"), str) else "")
    if not deck:
        raise AnkiError("草稿 frontmatter 缺少 deck，也未通过 --deck 指定")
    root = config["root_deck"]
    if deck != root and not deck.startswith(root + "::"):
        print(f"[WARN] 卡组 {deck} 不在 {root} 之下")

    cards = parse_cards(body)
    if not cards:
        raise AnkiError("草稿中没有找到卡片（每张卡以 `## ` 开头）")

    tags = normalize_tags(meta.get("tags", []))
    source = source_name(meta.get("source", ""))

    model_names = invoke(config, "modelNames")
    for key in ("basic_model", "cloze_model"):
        if config[key] not in model_names:
            raise AnkiError(f"笔记类型 {config[key]} 不存在，请先运行 setup")
    field_names = {
        "basic": model_fields(config, config["basic_model"]),
        "cloze": model_fields(config, config["cloze_model"]),
    }
    built, seen, skipped = [], set(), []
    for card in cards:
        if card["front"] in seen:
            skipped.append({"front": card["front"], "reason": "草稿内重复"})
            continue
        seen.add(card["front"])
        item = build_note(card, deck, tags, source, field_names)
        item["note"]["modelName"] = config[f"{item['model']}_model"]
        built.append(item)

    deck_exists = deck in invoke(config, "deckNames")
    if not deck_exists and not args.dry_run:
        invoke(config, "createDeck", deck=deck)
        print(f"[INFO] 已新建卡组 {deck}")
        deck_exists = True

    if deck_exists:
        checks = invoke(config, "canAddNotesWithErrorDetail", notes=[b["note"] for b in built])
        addable = [b for b, c in zip(built, checks) if c["canAdd"]]
        skipped += [
            {"front": b["front_text"], "reason": c.get("error", "")}
            for b, c in zip(built, checks)
            if not c["canAdd"]
        ]
        pending_verification = []
    else:
        print(f"[INFO] 卡组 {deck} 尚不存在，正式推送时将新建；本次 --dry-run 未执行 Anki 查重，以下条目标记为待验证")
        addable = []
        pending_verification = [{"front": b["front_text"], "type": b["model"]} for b in built]

    if args.dry_run:
        summary = {
            "file": str(path),
            "deck": deck,
            "dry_run": True,
            "deck_exists": deck_exists,
            "dedup_checked": deck_exists,
            "total": len(cards),
            "to_add": [{"front": b["front_text"], "type": b["model"]} for b in addable],
            "pending_verification": pending_verification,
            "skipped": skipped,
        }
        print_json(summary)
        return

    added, failed = [], []
    if addable:
        results = invoke(config, "addNotes", notes=[b["note"] for b in addable])
        if not isinstance(results, list) or len(results) != len(addable):
            raise AnkiError(f"addNotes 返回结果长度异常（预期 {len(addable)}，实际 {results!r}），未更新草稿状态")
        for b, note_id in zip(addable, results):
            if note_id is not None:
                added.append({"front": b["front_text"], "type": b["model"], "note_id": note_id})
            else:
                failed.append({"front": b["front_text"], "type": b["model"], "reason": "addNotes 返回 null（写入被拒绝或重复）"})

    status_updated = False
    if added and not failed:
        mark_pushed(path, text)
        status_updated = True
        print(f"[INFO] 实际新增 {len(added)} 张，跳过 {len(skipped)} 张；草稿状态已更新")
    elif failed:
        print(
            f"[WARN] 部分或全部写入失败：实际新增 {len(added)} 张，失败 {len(failed)} 张，跳过 {len(skipped)} 张；"
            "保留草稿原状态以便排查后重试"
        )
    else:
        print(f"[INFO] 实际新增 0 张，跳过 {len(skipped)} 张；未修改草稿状态")

    sync_requested = False
    sync_ok = False
    if added and config.get("auto_sync", False) and not args.no_sync:
        sync_requested = True
        sync_ok = run_sync(config)

    summary = {
        "file": str(path),
        "deck": deck,
        "dry_run": False,
        "total": len(cards),
        "added_count": len(added),
        "skipped_count": len(skipped),
        "failed_count": len(failed),
        "status_updated": status_updated,
        "sync_requested": sync_requested,
        "sync_ok": sync_ok,
        "added": added,
        "skipped": skipped,
        "failed": failed,
    }
    print_json(summary)
    if failed:
        sys.exit(1)


def run_sync(config):
    try:
        invoke(config, "sync", timeout=120)
    except AnkiError as e:
        print(f"[WARN] AnkiWeb 同步请求失败：{e}（请确认 Anki 已登录 AnkiWeb）")
        return False
    print("[INFO] AnkiConnect sync 请求已返回成功（请以 Anki 客户端实际同步状态为准）")
    return True


def cmd_weak(config, args):
    deck = args.deck or config["root_deck"]
    again_ids = set(invoke(config, "findCards", query=f'deck:"{deck}" rated:{args.days}:1'))
    leech_ids = set(invoke(config, "findCards", query=f'deck:"{deck}" prop:lapses>={args.lapses}'))
    card_ids = sorted(again_ids | leech_ids)
    cards = invoke(config, "cardsInfo", cards=card_ids) if card_ids else []

    note_ids = sorted({card["note"] for card in cards})
    notes = invoke(config, "notesInfo", notes=note_ids) if note_ids else []
    tags_by_note = {note["noteId"]: note["tags"] for note in notes}

    result = []
    for card in cards:
        item = {
            "card_id": card["cardId"],
            "note_id": card["note"],
            "ord": card.get("ord"),
            "front": html_to_text(first_field(card["fields"])),
            "back": html_to_text(second_field(card["fields"])),
            "deck": card["deckName"],
            "tags": tags_by_note.get(card["note"], []),
            "lapses": card["lapses"],
            "reps": card["reps"],
            "interval_days": card["interval"],
            "again_recently": card["cardId"] in again_ids,
            "leech": card["cardId"] in leech_ids,
        }
        if card.get("question"):
            item["question"] = html_to_text(card["question"])
        result.append(item)
    result.sort(key=lambda c: (c["lapses"], c["again_recently"]), reverse=True)
    print_json({
        "deck": deck,
        "days": args.days,
        "lapses_threshold": args.lapses,
        "count": len(result),
        "cards": result,
    })


def cmd_sync(config, args):
    if not run_sync(config):
        sys.exit(1)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--config",
        default=argparse.SUPPRESS,
        help="显式指定配置文件路径（覆盖 NORMALSKILLS_CONFIG 与 ~/.normalskills/config.json；兼容分段与旧平面格式）",
    )

    parser = argparse.ArgumentParser(
        description="Anki 制卡与弱项分析工具（AnkiConnect）",
        parents=[common],
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("check", parents=[common], help="检查 AnkiConnect 连接、卡组和笔记类型")
    sub.add_parser("config", parents=[common], help="打印生效配置")

    p_setup = sub.add_parser("setup", parents=[common], help="按 templates/ 创建缺失的笔记类型（加 --update 才更新已有模板与样式）")
    p_setup.add_argument("--update", action="store_true", help="显式更新已存在笔记类型的模板与样式")

    p_list = sub.add_parser("list", parents=[common], help="列出卡组内所有卡片正面")
    p_list.add_argument("--deck", help="卡组名，默认 root_deck")

    p_push = sub.add_parser("push", parents=[common], help="推送卡片草稿到 Anki")
    p_push.add_argument("file", help="草稿 Markdown 文件路径")
    p_push.add_argument("--deck", help="覆盖草稿 frontmatter 中的 deck")
    p_push.add_argument("--dry-run", action="store_true", help="只预检，不写入")
    p_push.add_argument("--no-sync", action="store_true", help="本次不触发 AnkiWeb 同步")

    p_weak = sub.add_parser("weak", parents=[common], help="导出答错/顽固卡片供弱项分析")
    p_weak.add_argument("--days", type=int, default=7, help="最近 N 天内按过“重来”的卡，默认 7")
    p_weak.add_argument("--lapses", type=int, default=3, help="遗忘次数阈值，默认 3")
    p_weak.add_argument("--deck", help="卡组名，默认 root_deck（含子卡组）")

    sub.add_parser("sync", parents=[common], help="触发 AnkiWeb 同步")

    args = parser.parse_args()
    handlers = {
        "check": cmd_check,
        "config": cmd_config,
        "setup": cmd_setup,
        "list": cmd_list,
        "push": cmd_push,
        "weak": cmd_weak,
        "sync": cmd_sync,
    }
    try:
        config = load_config(getattr(args, "config", None))
        handlers[args.command](config, args)
    except AnkiError as e:
        sys.exit(f"[ERROR] {e}")


if __name__ == "__main__":
    main()
