import http from "node:http";

const DEFAULT_GLIDE_URL = "http://127.0.0.1:11435/v1/systemone";
const LOOPBACK_HOSTS = new Set(["127.0.0.1", "localhost", "::1", "[::1]"]);
const MAX_STATE_CHARS = 2400;
const MAX_PREVIEW_CHARS = 280;
const DEFAULT_CONCURRENCY = 4;
const MAX_CONCURRENCY = 4;
const REQUEST_TIMEOUT_MS = 10000;

const PRIORITY_ORDER = {
  urgent_action: 0,
  important_context: 1,
  fyi_low: 2,
  noise: 3
};

const PRIORITY_CRITERIA = {
  urgent_action:
    "Direct question, approval request, incident, or blocker requiring the user's reply or action now",
  important_context:
    "Relevant engineering decision, status update, PR/deployment note, or technical discussion worth reading",
  fyi_low:
    "Routine status, meeting logistics, or minor update needing no action",
  noise:
    "Automated bot notification, reaction, join/leave alert, newsletter, or irrelevant chatter"
};

export function parseLoopbackUrl(rawUrl) {
  const value = String(rawUrl || DEFAULT_GLIDE_URL).trim();
  const parsed = new URL(value);
  if (parsed.protocol !== "http:") {
    throw new Error(`GLiDE URL must use http: protocol (got ${parsed.protocol})`);
  }
  const host = parsed.hostname.toLowerCase();
  if (!LOOPBACK_HOSTS.has(host)) {
    throw new Error(`GLiDE URL must be loopback-only (got ${parsed.hostname})`);
  }
  return {
    hostname: host.startsWith("[") && host.endsWith("]") ? host.slice(1, -1) : host,
    port: parsed.port ? Number(parsed.port) : 80,
    path: `${parsed.pathname || "/"}${parsed.search || ""}`
  };
}

function scrubSecrets(text) {
  return String(text || "")
    .replace(/Bearer\s+[A-Za-z0-9\-._~+/]+=*/gi, "Bearer [REDACTED]")
    .replace(/\bsk-[A-Za-z0-9]{12,}\b/g, "sk-[REDACTED]")
    .replace(/\bghp_[A-Za-z0-9]{16,}\b/g, "ghp_[REDACTED]")
    .replace(/\bxox[baprs]-[A-Za-z0-9-]{10,}\b/g, "xox-[REDACTED]")
    .replace(/(?:api[_-]?key|secret|token|password)\s*[:=]\s*[^\s"',;]{6,}/gi, "[REDACTED_CREDENTIAL]")
    .replace(/\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b/g, "[REDACTED_JWT]");
}

function truncateText(text, maxChars) {
  const clean = scrubSecrets(text).replace(/\s+/g, " ").trim();
  if (clean.length <= maxChars) {
    return clean;
  }
  return `${clean.slice(0, Math.max(0, maxChars - 3))}...`;
}

function normalizeItem(item, index) {
  const obj = item && typeof item === "object" ? item : { text: String(item ?? "") };
  const id = String(obj.id || obj.chatId || obj.messageId || `item_${index}`);
  const from = String(
    obj.from || obj.sender || obj.lastMessageFrom || obj.organizer || ""
  ).trim();
  const subject = String(obj.subject || obj.title || obj.chatName || "").trim();
  const body = String(
    obj.preview ||
      obj.bodyPreview ||
      obj.lastMessagePreview ||
      obj.body ||
      obj.content ||
      obj.text ||
      ""
  ).trim();
  const timestamp = String(
    obj.timestamp || obj.receivedDateTime || obj.createdDateTime || ""
  ).trim();
  return {
    id: truncateText(id, 160),
    from: truncateText(from, 120),
    subject: truncateText(subject, 240),
    preview: truncateText(body, MAX_PREVIEW_CHARS),
    timestamp: truncateText(timestamp, 64),
    rawBody: scrubSecrets(body),
    rawItem: obj
  };
}

function buildCappedState(norm) {
  const stateObj = {
    id: norm.id,
    from: norm.from,
    subject: norm.subject,
    preview: norm.rawBody,
    timestamp: norm.timestamp
  };
  let serialized = JSON.stringify(stateObj);
  if (serialized.length <= MAX_STATE_CHARS) {
    return stateObj;
  }
  const overhead = serialized.length - stateObj.preview.length;
  const allowedPreview = Math.max(120, MAX_STATE_CHARS - overhead - 16);
  stateObj.preview = truncateText(stateObj.preview, allowedPreview);
  return stateObj;
}

function postLoopbackJson(target, payload, timeoutMs = REQUEST_TIMEOUT_MS) {
  return new Promise((resolve, reject) => {
    const body = Buffer.from(JSON.stringify(payload), "utf8");
    const req = http.request(
      {
        hostname: target.hostname,
        port: target.port,
        path: target.path,
        method: "POST",
        agent: false,
        headers: {
          "Content-Type": "application/json",
          "Content-Length": body.length
        }
      },
      (res) => {
        const chunks = [];
        res.on("data", (chunk) => chunks.push(chunk));
        res.on("end", () => {
          const text = Buffer.concat(chunks).toString("utf8");
          if (res.statusCode !== 200) {
            reject(
              new Error(`GLiDE HTTP ${res.statusCode}: ${text.slice(0, 200)}`)
            );
            return;
          }
          try {
            resolve(JSON.parse(text));
          } catch (err) {
            reject(new Error(`Invalid GLiDE JSON response: ${err.message}`));
          }
        });
      }
    );
    req.setTimeout(timeoutMs, () => {
      req.destroy(new Error(`GLiDE request timed out after ${timeoutMs}ms`));
    });
    req.on("error", reject);
    req.write(body);
    req.end();
  });
}

function keywordFallback(norm, focusTopic) {
  const text = `${norm.from} ${norm.subject} ${norm.rawBody}`.toLowerCase();
  let priority = "fyi_low";
  if (
    /\b(outage|incident|sev[0-2]|p0|p1|urgent|blocker|rollback|approve|approval|500s|down|broken)\b/.test(
      text
    )
  ) {
    priority = "urgent_action";
  } else if (
    /\b(bot|automated|newsletter|unsubscribe|reacted|liked|joined|left|digest|ci-bot|noreply|no-reply)\b/.test(
      text
    )
  ) {
    priority = "noise";
  } else if (
    /\b(pr|pull request|deploy|deployment|architecture|latency|decision|review|rfc|migration|snowflake|opal)\b/.test(
      text
    )
  ) {
    priority = "important_context";
  }
  let topicMatch = null;
  if (focusTopic) {
    const tokens = focusTopic
      .toLowerCase()
      .split(/\s+/)
      .filter((t) => t.length > 2);
    const hits = tokens.filter((t) => text.includes(t)).length;
    topicMatch = hits > 0 ? "match" : "unrelated";
  }
  return {
    priority,
    confidence: 0.6,
    topicMatch,
    inputTokens: 0,
    outputTokens: 0
  };
}

async function runPool(items, concurrency, worker) {
  const results = new Array(items.length);
  let cursor = 0;
  const width = Math.max(1, Math.min(concurrency, items.length || 1));
  const runners = Array.from({ length: width }, async () => {
    while (cursor < items.length) {
      const idx = cursor++;
      results[idx] = await worker(items[idx], idx);
    }
  });
  await Promise.all(runners);
  return results;
}

export async function triageItems({
  items = [],
  focusTopic = "",
  minConfidence = 0.55,
  includeNoise = false,
  onlyActionable = false,
  maxConcurrency = DEFAULT_CONCURRENCY,
  glideUrl = process.env.GLIDE_DECISION_URL || DEFAULT_GLIDE_URL
} = {}) {
  const startedAt = Date.now();
  const list = Array.isArray(items) ? items : [];
  const cleanTopic = truncateText(focusTopic, 200);
  const target = parseLoopbackUrl(glideUrl);
  const concurrency = Math.max(
    1,
    Math.min(MAX_CONCURRENCY, Number(maxConcurrency) || DEFAULT_CONCURRENCY)
  );
  const threshold = Number.isFinite(Number(minConfidence))
    ? Number(minConfidence)
    : 0.55;

  const normalized = list.map((item, idx) => normalizeItem(item, idx));
  const rawCharsTotal = normalized.reduce(
    (sum, n) => sum + JSON.stringify(n.rawItem).length,
    0
  );

  let glideAvailable = true;
  let localInputTokens = 0;
  let localOutputTokens = 0;

  const questions = {
    priority: {
      type: "choice",
      instructions: "Classify the message priority for the user.",
      criteria: PRIORITY_CRITERIA
    }
  };
  if (cleanTopic) {
    questions.topic_match = {
      type: "choice",
      instructions: `Does this message relate to the focus topic: "${cleanTopic}"?`,
      criteria: {
        match: `Directly discusses or relates to ${cleanTopic}`,
        unrelated: `Does not relate to ${cleanTopic}`
      }
    };
  }

  const scored = await runPool(normalized, concurrency, async (norm) => {
    if (!glideAvailable) {
      return { norm, ...keywordFallback(norm, cleanTopic) };
    }
    try {
      const resp = await postLoopbackJson(target, {
        state: buildCappedState(norm),
        questions
      });
      const ans = resp?.answers || {};
      const p = ans.priority || {};
      const t = ans.topic_match || {};
      const pChoice = typeof p.choice === "string" ? p.choice.trim() : "";
      const pConf = Number(p.confidence);
      const tChoice = cleanTopic ? (typeof t.choice === "string" ? t.choice.trim() : "") : "ok";
      if (!pChoice || !Number.isFinite(pConf) || pConf < 0 || pConf > 1 || !(pChoice in PRIORITY_ORDER) || !tChoice) {
        throw new Error("GLiDE response missing valid priority/confidence");
      }
      const usage = resp?.usage || {};
      const inTok = Number(usage.input_tokens || 0);
      const outTok = Number(usage.output_tokens || 0);
      localInputTokens += inTok;
      localOutputTokens += outTok;
      return {
        norm,
        priority: pChoice,
        confidence: pConf,
        topicMatch: cleanTopic ? tChoice : null,
        inputTokens: inTok,
        outputTokens: outTok
      };
    } catch {
      glideAvailable = false;
      return { norm, ...keywordFallback(norm, cleanTopic) };
    }
  });

  const counts = {
    urgent_action: 0,
    important_context: 0,
    fyi_low: 0,
    noise: 0
  };
  for (const row of scored) {
    if (counts[row.priority] !== undefined) {
      counts[row.priority] += 1;
    }
  }

  const keptRows = scored
    .filter((row) => {
      if (glideAvailable && row.confidence < threshold) {
        return false;
      }
      if (includeNoise) {
        return true;
      }
      if (row.priority === "noise") {
        return false;
      }
      if (onlyActionable && row.priority !== "urgent_action") {
        return false;
      }
      if (row.priority === "urgent_action" || row.priority === "important_context") {
        if (cleanTopic && row.topicMatch === "unrelated" && row.priority !== "urgent_action") {
          return row.confidence >= threshold;
        }
        return true;
      }
      if (cleanTopic && row.topicMatch === "match") {
        return true;
      }
      return false;
    })
    .sort((a, b) => {
      const pa = PRIORITY_ORDER[a.priority] ?? 9;
      const pb = PRIORITY_ORDER[b.priority] ?? 9;
      if (pa !== pb) {
        return pa - pb;
      }
      return b.confidence - a.confidence;
    });

  const kept = keptRows.map((row) => {
    const entry = {
      id: row.norm.id,
      from: row.norm.from,
      subject: row.norm.subject,
      preview: row.norm.preview,
      timestamp: row.norm.timestamp,
      priority: row.priority,
      confidence: Number(row.confidence.toFixed(3))
    };
    if (cleanTopic) {
      entry.topicMatch = row.topicMatch;
    }
    return entry;
  });

  const returnedCharsTotal = JSON.stringify(kept).length;
  const savedChars = Math.max(0, rawCharsTotal - returnedCharsTotal);
  const wallMs = Date.now() - startedAt;

  return {
    glideAvailable,
    focusTopic: cleanTopic || null,
    kept,
    counts,
    tokenSavings: {
      totalItems: normalized.length,
      keptItems: kept.length,
      droppedItems: Math.max(0, normalized.length - kept.length),
      rawCharsTotal,
      returnedCharsTotal,
      estimatedAgentTokensSaved: Math.round(savedChars / 4),
      localInputTokens,
      localOutputTokens,
      wallMs
    }
  };
}

export async function triageTeamsUnread({
  listChatsFn,
  limitChats = 20,
  unreadOnly = true,
  focusTopic = "",
  includeNoise = false,
  minConfidence = 0.55,
  glideUrl = DEFAULT_GLIDE_URL
} = {}) {
  if (!listChatsFn) {
    const mod = await import("./teams_ops.mjs");
    listChatsFn = mod.listChats;
  }
  const fetched = await listChatsFn({ limit: limitChats });
  let chats = Array.isArray(fetched?.chats) ? fetched.chats : [];
  const hasUnreadMeta = chats.some((c) => typeof c.isUnread === "boolean");
  const unreadOnlyApplied = Boolean(unreadOnly && hasUnreadMeta);
  if (unreadOnlyApplied) {
    chats = chats.filter((c) => c.isUnread === true);
  }
  const items = chats.map((c) => ({
    id: c.chatId || "",
    from: c.lastMessageFrom || "",
    subject: c.title || "",
    preview: c.lastMessagePreview || "",
    timestamp: c.timestamp || "",
    chatType: c.chatType || ""
  }));
  const triaged = await triageItems({
    items,
    focusTopic,
    includeNoise,
    minConfidence,
    maxConcurrency: DEFAULT_CONCURRENCY,
    glideUrl
  });
  return {
    source: fetched?.source || "teams_web",
    unreadOnlyApplied,
    unreadMetadataAvailable: hasUnreadMeta,
    ...triaged
  };
}

export async function triageM365Mail({
  searchMailFn,
  query = "",
  folder = "inbox",
  limit = 25,
  focusTopic = "",
  includeNoise = false,
  minConfidence = 0.55,
  glideUrl = DEFAULT_GLIDE_URL
} = {}) {
  if (!searchMailFn) {
    const mod = await import("./m365_ops.mjs");
    searchMailFn = mod.searchMail;
  }
  const fetched = await searchMailFn({ query, folder, limit });
  const messages = Array.isArray(fetched?.messages) ? fetched.messages : [];
  const items = messages.map((m) => ({
    id: m.id || "",
    from: m.from || "",
    subject: m.subject || "",
    preview: m.bodyPreview || "",
    timestamp: m.receivedDateTime || "",
    isRead: m.isRead,
    webLink: m.webLink || ""
  }));
  const triaged = await triageItems({
    items,
    focusTopic,
    includeNoise,
    minConfidence,
    maxConcurrency: DEFAULT_CONCURRENCY,
    glideUrl
  });
  return {
    source: fetched?.source || "graph_mail",
    query: fetched?.query ?? null,
    folder: fetched?.folder ?? null,
    ...triaged
  };
}
