// my-tools-core.js —— 「我的工具」纯函数核心：示例、命名、表单与 JSON Schema 互转、保存载荷。
// 说明：不碰 DOM，只把接口挂到 window.MyToolsCore；加载顺序见 panel/ui.html。
// 这里的示例只用于预填新建表单：manifest 显式 permission=full、enabled=false，
// 代码在沙箱里以 full 权限运行；writes 如实声明，不把任意代码工具说成只读。
(function () {
  "use strict";

  var NAME_RE = /^custom_[a-z][a-z0-9_]{0,47}$/;
  var SLUG_RE = /^[a-z][a-z0-9_]{0,47}$/;
  var PARAM_NAME_RE = /^[A-Za-z_][A-Za-z0-9_-]{0,63}$/;
  var MAX_NAME_LEN = 55; // custom_ + 48
  var FORM_TYPES = { text: "string", number: "number", boolean: "boolean" };

  var EXAMPLES = [
    {
      id: "text_stats",
      title: "字数统计",
      summary: "统计文本的字符数、行数与词数，只输出 JSON，不写文件。",
      risk: "只在沙箱里计算并输出；不声明写入参数，但代码仍以 full 权限运行，每次调用都要确认。",
      manifest: {
        schema: 1,
        name: "custom_text_stats",
        display_name: "字数统计",
        description: "统计一段文本的字符数、非空白字符数、行数与词数，返回 JSON。只做计算，不读写文件。",
        permission: "full",
        params: {
          type: "object",
          properties: { text: { type: "string", description: "要统计的文本" } },
          required: ["text"],
        },
        suggested: { modes: ["standard"], min_tier: 1 },
        timeout_ms: 15000,
        output_chars: 2000,
        enabled: false,
        writes: { params: [], snapshot: false },
      },
      code: [
        "import json, sys",
        "",
        "args = json.load(sys.stdin)",
        "text = args.get(\"text\")",
        "if not isinstance(text, str):",
        "    print(\"text 必须是字符串\", file=sys.stderr)",
        "    sys.exit(2)",
        "out = {",
        "    \"chars\": len(text),",
        "    \"non_space_chars\": sum(1 for ch in text if not ch.isspace()),",
        "    \"lines\": len(text.splitlines()),",
        "    \"words\": len(text.split()),",
        "}",
        "print(json.dumps(out, ensure_ascii=False))",
      ].join("\n") + "\n",
    },
    {
      id: "text_tidy",
      title: "文本整理",
      summary: "统一换行、去掉行尾空白、合并连续空行，只返回整理后的文本。",
      risk: "只在沙箱里整理并输出；不声明写入参数，但代码仍以 full 权限运行，每次调用都要确认。",
      manifest: {
        schema: 1,
        name: "custom_text_tidy",
        display_name: "文本整理",
        description: "整理粘贴进来的文本：统一换行、去掉行尾空白、合并连续空行。只返回结果，不读写文件。",
        permission: "full",
        params: {
          type: "object",
          properties: { text: { type: "string", description: "要整理的文本" } },
          required: ["text"],
        },
        suggested: { modes: ["standard"], min_tier: 1 },
        timeout_ms: 15000,
        output_chars: 8000,
        enabled: false,
        writes: { params: [], snapshot: false },
      },
      code: [
        "import json, sys",
        "",
        "args = json.load(sys.stdin)",
        "text = args.get(\"text\")",
        "if not isinstance(text, str):",
        "    print(\"text 必须是字符串\", file=sys.stderr)",
        "    sys.exit(2)",
        "lines = [line.rstrip() for line in text.replace(\"\\r\\n\", \"\\n\").replace(\"\\r\", \"\\n\").split(\"\\n\")]",
        "out = []",
        "blank = False",
        "for line in lines:",
        "    if not line:",
        "        if blank:",
        "            continue",
        "        blank = True",
        "        out.append(\"\")",
        "    else:",
        "        blank = False",
        "        out.append(line)",
        "while out and not out[0]:",
        "    out.pop(0)",
        "while out and not out[-1]:",
        "    out.pop()",
        "print(\"\\n\".join(out))",
      ].join("\n") + "\n",
    },
    {
      id: "workspace_write",
      title: "工作区写文件",
      summary: "把给定内容写到工作区内的相对路径，并返回实际写入路径与字节数。",
      risk: "会写入工作区文件；manifest 声明写入参数 path、content。请在允许前核对路径与内容，代码仍在沙箱里以 full 权限运行。",
      manifest: {
        schema: 1,
        name: "custom_workspace_write",
        display_name: "工作区写文件",
        description: "把 content 写入工作区内的相对路径 path（不允许越出工作区），返回写入路径与字节数。会创建父目录并覆盖同名文件。",
        permission: "full",
        params: {
          type: "object",
          properties: {
            path: { type: "string", description: "工作区内的相对路径，例如 notes/out.txt" },
            content: { type: "string", description: "要写入的文本内容" },
          },
          required: ["path", "content"],
        },
        suggested: { modes: ["standard"], min_tier: 1 },
        timeout_ms: 15000,
        output_chars: 2000,
        enabled: false,
        writes: { params: ["path", "content"], snapshot: false },
      },
      code: [
        "import json, sys",
        "from pathlib import Path",
        "",
        "args = json.load(sys.stdin)",
        "rel = args.get(\"path\")",
        "content = args.get(\"content\")",
        "if not isinstance(rel, str) or not rel.strip():",
        "    print(\"path 不能为空\", file=sys.stderr)",
        "    sys.exit(2)",
        "if not isinstance(content, str):",
        "    print(\"content 必须是字符串\", file=sys.stderr)",
        "    sys.exit(2)",
        "root = Path.cwd().resolve()",
        "target = (root / rel).resolve()",
        "try:",
        "    target.relative_to(root)",
        "except ValueError:",
        "    print(\"path 必须位于工作区内\", file=sys.stderr)",
        "    sys.exit(2)",
        "if target.is_dir():",
        "    print(\"path 指向目录\", file=sys.stderr)",
        "    sys.exit(2)",
        "target.parent.mkdir(parents=True, exist_ok=True)",
        "target.write_text(content, encoding=\"utf-8\")",
        "print(json.dumps({\"ok\": True, \"path\": str(target.relative_to(root)), \"bytes\": len(content.encode(\"utf-8\"))}, ensure_ascii=False))",
      ].join("\n") + "\n",
    },
    {
      id: "local_command",
      title: "本地命令",
      summary: "在工作区里运行给出的本机命令，返回标准输出、错误输出与退出码。",
      risk: "命令可读写工作区、可访问网络（取决于本机沙箱级别）；manifest 声明 command 为写入参数。它不是只读工具，代码在沙箱里以 full 权限运行。",
      manifest: {
        schema: 1,
        name: "custom_local_command",
        display_name: "本地命令",
        description: "在工作区目录运行操作者给出的本机命令（最长 15 秒），返回标准输出、错误输出与退出码。命令可能修改工作区文件或访问网络。",
        permission: "full",
        params: {
          type: "object",
          properties: { command: { type: "string", description: "要执行的命令，例如 python --version" } },
          required: ["command"],
        },
        suggested: { modes: ["code"], min_tier: 1 },
        timeout_ms: 20000,
        output_chars: 4000,
        enabled: false,
        writes: { params: ["command"], snapshot: false },
      },
      code: [
        "import json, subprocess, sys",
        "",
        "args = json.load(sys.stdin)",
        "command = args.get(\"command\")",
        "if not isinstance(command, str) or not command.strip():",
        "    print(\"command 不能为空\", file=sys.stderr)",
        "    sys.exit(2)",
        "try:",
        "    proc = subprocess.run(command, shell=True, capture_output=True, text=True, timeout=15)",
        "except subprocess.TimeoutExpired:",
        "    print(\"命令执行超时（15 秒）\", file=sys.stderr)",
        "    sys.exit(124)",
        "if proc.stdout:",
        "    sys.stdout.write(proc.stdout)",
        "if proc.stderr:",
        "    sys.stderr.write(proc.stderr)",
        "sys.exit(proc.returncode)",
      ].join("\n") + "\n",
    },
  ];

  function clone(value, fallback) {
    try {
      return JSON.parse(JSON.stringify(value));
    } catch (err) {
      return fallback;
    }
  }

  function normalizeName(raw) {
    var text = String(raw == null ? "" : raw).trim();
    if (!text) return "";
    if (text.indexOf("custom_") === 0) return text;
    if (SLUG_RE.test(text)) return "custom_" + text;
    return "custom_" + text.replace(/^custom_+/, "");
  }

  function validName(name) {
    return NAME_RE.test(String(name || ""));
  }

  function uniqueName(baseName, taken, suffix) {
    var used = {};
    (Array.isArray(taken) ? taken : []).forEach(function (item) {
      var name = normalizeName(item);
      if (name) used[name] = true;
    });
    var slug = String(baseName || "").trim().replace(/^custom_/, "");
    if (!SLUG_RE.test(slug)) slug = "my_tool";
    if (suffix === "copy") {
      slug = slug.replace(/_copy\d*$/, "") || "my_tool";
      var copyTail = "_copy";
      var copyBase = slug.slice(0, 48 - copyTail.length);
      var first = "custom_" + copyBase + copyTail;
      if (!used[first]) return first;
      for (var i = 2; i < 1000; i += 1) {
        var tail = "_copy" + i;
        var candidate = "custom_" + slug.slice(0, 48 - tail.length) + tail;
        if (!used[candidate]) return candidate;
      }
      return first;
    }
    var base = "custom_" + slug.slice(0, 48);
    if (!used[base]) return base;
    for (var j = 2; j < 1000; j += 1) {
      var extra = "_" + j;
      var next = "custom_" + slug.slice(0, 48 - extra.length) + extra;
      if (!used[next]) return next;
    }
    return base;
  }

  function normalizeWrites(writes) {
    var source = writes && typeof writes === "object" ? writes : {};
    return {
      params: Array.isArray(source.params) ? source.params.map(String) : [],
      snapshot: !!source.snapshot,
    };
  }

  function normalizeSuggested(suggested) {
    var source = suggested && typeof suggested === "object" ? suggested : {};
    var modes = Array.isArray(source.modes) ? source.modes.map(String) : [];
    var tier = Number(source.min_tier);
    return { modes: modes, min_tier: tier === 2 || tier === 3 ? tier : 1 };
  }

  function copyDisplayName(text) {
    var name = String(text || "").trim();
    if (!name) return name;
    var suffix = "（副本）";
    while (name.length > suffix.length && name.slice(-suffix.length) === suffix) {
      name = name.slice(0, -suffix.length).trim();
    }
    var room = 60 - suffix.length;
    if (room < 1) return name.slice(0, 60);
    return name.slice(0, room) + suffix;
  }

  function fromTool(tool, opts) {
    var t = tool || {};
    var copy = !!(opts && opts.copy);
    var base = {
      schema: 1,
      name: String(t.name || ""),
      display_name: String(t.display_name || t.name || ""),
      description: String(t.description || t.desc || ""),
      params: clone(t.params, { type: "object", properties: {} }),
      permission: "full",
      suggested: normalizeSuggested(t.suggested),
      timeout_ms: Number(t.timeout_ms) || 15000,
      output_chars: Number(t.output_chars) || 8000,
      enabled: !!t.enabled,
      writes: normalizeWrites(t.writes),
    };
    var descriptionEn = String(t.description_en || t.desc_en || "");
    if (descriptionEn) base.description_en = descriptionEn;
    if (copy) {
      base.display_name = copyDisplayName(base.display_name);
    } else {
      base.exclusive_group = String(t.exclusive_group || "");
      base.overlaps = clone(t.overlaps, []);
    }
    return base;
  }

  function fromExample(example, name) {
    var base = clone((example && example.manifest) || {}, {});
    base.name = normalizeName(name || base.name);
    base.permission = "full";
    base.enabled = false;
    base.writes = normalizeWrites(base.writes);
    return base;
  }

  function formToSchema(items) {
    var rows = Array.isArray(items) ? items : [];
    var properties = {};
    var required = [];
    var errors = [];
    rows.forEach(function (item, index) {
      var name = String((item && item.name) || "").trim();
      if (!PARAM_NAME_RE.test(name)) {
        errors.push({ code: "name_invalid", index: index, name: name });
        return;
      }
      if (Object.prototype.hasOwnProperty.call(properties, name)) {
        errors.push({ code: "name_duplicate", index: index, name: name });
        return;
      }
      var type = String((item && item.type) || "text").trim().toLowerCase();
      if (!Object.prototype.hasOwnProperty.call(FORM_TYPES, type)) {
        errors.push({ code: "type_invalid", index: index, name: name });
        return;
      }
      var prop = { type: FORM_TYPES[type] };
      var desc = String((item && item.description) || "").trim();
      if (desc) prop.description = desc;
      properties[name] = prop;
      if (item && item.required) required.push(name);
    });
    var schema = { type: "object", properties: properties };
    if (required.length) schema.required = required;
    return { schema: schema, errors: errors };
  }

  function schemaToForm(schema) {
    if (!schema || typeof schema !== "object" || Array.isArray(schema)) {
      return { ok: false, reason: "schema_not_object" };
    }
    var topKeys = Object.keys(schema);
    for (var i = 0; i < topKeys.length; i += 1) {
      if (["type", "properties", "required"].indexOf(topKeys[i]) < 0) {
        return { ok: false, reason: "advanced_key" };
      }
    }
    if (schema.type !== "object") return { ok: false, reason: "not_object" };
    var props = schema.properties === undefined ? {} : schema.properties;
    if (!props || typeof props !== "object" || Array.isArray(props)) {
      return { ok: false, reason: "properties_invalid" };
    }
    var required = schema.required === undefined ? [] : schema.required;
    if (!Array.isArray(required) || required.some(function (item) { return typeof item !== "string"; })) {
      return { ok: false, reason: "required_invalid" };
    }
    var requiredSet = {};
    required.forEach(function (name) {
      if (!Object.prototype.hasOwnProperty.call(props, name)) {
        return;
      }
      requiredSet[name] = true;
    });
    if (Object.keys(requiredSet).length !== required.length) {
      return { ok: false, reason: "required_invalid" };
    }
    var items = [];
    var names = Object.keys(props);
    for (var j = 0; j < names.length; j += 1) {
      var name = names[j];
      if (!PARAM_NAME_RE.test(name)) return { ok: false, reason: "name_invalid" };
      var node = props[name];
      if (!node || typeof node !== "object" || Array.isArray(node)) {
        return { ok: false, reason: "property_invalid" };
      }
      var keys = Object.keys(node);
      for (var k = 0; k < keys.length; k += 1) {
        if (keys[k] !== "type" && keys[k] !== "description") {
          return { ok: false, reason: "advanced_key" };
        }
      }
      var kind = node.type === "string" ? "text"
        : (node.type === "number" ? "number" : (node.type === "boolean" ? "boolean" : ""));
      if (!kind) return { ok: false, reason: "type_invalid" };
      if (node.description !== undefined && typeof node.description !== "string") {
        return { ok: false, reason: "description_invalid" };
      }
      items.push({
        name: name,
        type: kind,
        required: !!requiredSet[name],
        description: node.description || "",
      });
    }
    return { ok: true, items: items, schema: clone(schema, schema) };
  }

  function parseSchema(text) {
    var raw = String(text == null ? "" : text).trim();
    if (!raw) raw = "{}";
    var value;
    try {
      value = JSON.parse(raw);
    } catch (err) {
      return { ok: false, reason: "json", message: String((err && err.message) || err) };
    }
    if (!value || typeof value !== "object" || Array.isArray(value)) {
      return { ok: false, reason: "schema_not_object" };
    }
    return { ok: true, schema: value };
  }

  function cleanFormItems(items) {
    return (Array.isArray(items) ? items : []).map(function (item) {
      return {
        name: String((item && item.name) || "").trim(),
        type: String((item && item.type) || "text").trim().toLowerCase(),
        required: !!(item && item.required),
        description: String((item && item.description) || "").trim(),
      };
    });
  }

  function buildPayload(input) {
    var opts = input || {};
    var creating = !opts.editing;
    var base = opts.base && typeof opts.base === "object" ? opts.base : {};
    var payload = {};
    if (creating) {
      ["description_en", "output_chars", "suggested", "exclusive_group", "overlaps"]
        .forEach(function (key) {
          if (base[key] !== undefined && base[key] !== null) {
            payload[key] = clone(base[key], base[key]);
          }
        });
      payload.permission = "full";
      payload.enabled = !!opts.enabled;
      payload.writes = base.writes !== undefined
        ? normalizeWrites(base.writes) : { params: [], snapshot: false };
    } else {
      payload.enabled = !!opts.enabled;
    }
    var displayName = String(opts.displayName || "").trim();
    if (displayName) payload.display_name = displayName;
    payload.description = String(opts.description || "").trim();
    payload.timeout_ms = Number(opts.timeoutMs);
    payload.code = String(opts.code == null ? "" : opts.code);
    if (opts.mode === "advanced") {
      payload.params = clone(opts.params, opts.params);
      delete payload.form_items;
    } else {
      payload.form_items = cleanFormItems(opts.formItems);
      delete payload.params;
      if (creating) {
        var allowed = {};
        payload.form_items.forEach(function (item) { allowed[item.name] = true; });
        var params = Array.isArray(payload.writes.params) ? payload.writes.params : [];
        payload.writes = {
          params: params.filter(function (name) { return allowed[name]; }),
          snapshot: !!payload.writes.snapshot,
        };
      }
    }
    payload.name = creating ? normalizeName(opts.name) : String(opts.editing);
    return payload;
  }

  function modelPreview(name, description, schema) {
    return JSON.stringify({
      name: normalizeName(name),
      description: String(description || ""),
      parameters: clone(schema, { type: "object", properties: {} }),
    }, null, 2);
  }

  window.MyToolsCore = {
    EXAMPLES: EXAMPLES,
    FORM_TYPES: FORM_TYPES,
    NAME_RE: NAME_RE,
    PARAM_NAME_RE: PARAM_NAME_RE,
    MAX_NAME_LEN: MAX_NAME_LEN,
    clone: clone,
    normalizeName: normalizeName,
    validName: validName,
    uniqueName: uniqueName,
    normalizeWrites: normalizeWrites,
    normalizeSuggested: normalizeSuggested,
    copyDisplayName: copyDisplayName,
    fromTool: fromTool,
    fromExample: fromExample,
    formToSchema: formToSchema,
    schemaToForm: schemaToForm,
    parseSchema: parseSchema,
    cleanFormItems: cleanFormItems,
    buildPayload: buildPayload,
    modelPreview: modelPreview,
  };
})();
