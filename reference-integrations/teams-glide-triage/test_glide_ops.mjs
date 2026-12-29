import test from "node:test";
import assert from "node:assert/strict";
import http from "node:http";
import { execFileSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { parseLoopbackUrl, triageItems, triageTeamsUnread } from "./glide_ops.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));

const REALISTIC_BATCH = [
  {
    id: "msg-outage",
    from: "OnCall Bot / Maya Patel",
    subject: "URGENT: Prod API 500s spiking in west-us-2",
    preview:
      "Error rate jumped to 18% on orders-ingest after deploy #482. Need your approval right now to roll back to #481.",
    timestamp: "2026-12-24T03:10:00Z"
  },
  {
    id: "msg-pr",
    from: "Devon Brooks",
    subject: "PR #1942 approval needed before freeze",
    preview:
      "Can you review and approve PR #1942 adding Snowflake OPAL latency partition pruning? Blocking today's release cut.",
    timestamp: "2026-12-24T03:05:00Z"
  },
  {
    id: "msg-qoe",
    from: "Priya Nair",
    subject: "QoE telemetry architecture & Snowflake OPAL latency notes",
    preview:
      "Updated the ADR with p95 Snowflake OPAL latency measurements (down from 4.2s to 680ms) after clustering by event_date.",
    timestamp: "2026-12-24T02:50:00Z"
  },
  {
    id: "msg-ci-spam",
    from: "github-actions[bot]",
    subject: "[CI] Build #9912 succeeded on branch chore/deps",
    preview:
      "Automated workflow notification: all 42 matrix jobs passed. No action required. Do not reply to this automated bot.",
    timestamp: "2026-12-24T02:40:00Z"
  },
  {
    id: "msg-reaction",
    from: "Teams System",
    subject: "Samira reacted to your message",
    preview: "Samira Chen liked your message in Engineering Standup.",
    timestamp: "2026-12-24T02:30:00Z"
  },
  {
    id: "msg-newsletter",
    from: "Cloud Weekly Newsletter",
    subject: "Cloud Weekly Digest: Top 10 Kubernetes trends",
    preview:
      "Subscribe for more weekly cloud articles! Click here to unsubscribe from this marketing newsletter.",
    timestamp: "2026-12-24T02:00:00Z"
  }
];

function classifyMockPayload(payloadText) {
  const lower = payloadText.toLowerCase();
  let priority = "important_context";
  if (lower.includes("urgent:") || lower.includes("approval needed") || lower.includes("roll back")) {
    priority = "urgent_action";
  } else if (
    lower.includes("github-actions[bot]") ||
    lower.includes("reacted to your message") ||
    lower.includes("unsubscribe")
  ) {
    priority = "noise";
  }
  const topicMatch = lower.includes("snowflake opal latency") ? "match" : "no_match";
  return {
    answers: {
      priority: { choice: priority, confidence: 0.94 },
      topic_match: { choice: topicMatch, confidence: 0.92 }
    },
    usage: { input_tokens: 48, output_tokens: 0 }
  };
}

async function resolveGlideEndpoint() {
  const probe = new Promise((resolve) => {
    const req = http.request(
      {
        hostname: "127.0.0.1",
        port: 11435,
        path: "/v1/systemone",
        method: "POST",
        headers: { "Content-Type": "application/json" },
        timeout: 400
      },
      (res) => {
        res.resume();
        resolve(res.statusCode >= 200 && res.statusCode < 500);
      }
    );
    req.on("error", () => resolve(false));
    req.on("timeout", () => {
      req.destroy();
      resolve(false);
    });
    req.end(JSON.stringify({ state: "ping", questions: { ok: { choices: ["yes", "no"] } } }));
  });

  if (await probe) {
    return { url: "http://127.0.0.1:11435/v1/systemone", close: async () => {} };
  }

  const server = http.createServer((req, res) => {
    const chunks = [];
    req.on("data", (c) => chunks.push(c));
    req.on("end", () => {
      const body = Buffer.concat(chunks).toString("utf8");
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(JSON.stringify(classifyMockPayload(body)));
    });
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const { port } = server.address();
  return {
    url: `http://127.0.0.1:${port}/v1/systemone`,
    close: () => new Promise((resolve) => server.close(resolve))
  };
}

test("triageItems classifies 6-message batch via GLiDE endpoint with 0 output tokens", async () => {
  const endpoint = await resolveGlideEndpoint();
  try {
    const res = await triageItems({
      items: REALISTIC_BATCH,
      maxConcurrency: 4,
      glideUrl: endpoint.url
    });

    assert.equal(res.glideAvailable, true);
    assert.equal(res.tokenSavings.totalItems, 6);
    assert.equal(res.tokenSavings.localOutputTokens, 0);
    assert.ok(res.tokenSavings.estimatedAgentTokensSaved > 0);
    assert.ok(
      res.tokenSavings.wallMs < 4000,
      `Expected wallMs < 4000, got ${res.tokenSavings.wallMs}`
    );

    const keptIds = new Set(res.kept.map((k) => k.id));
    assert.ok(keptIds.has("msg-outage"), "urgent outage must be kept");
    assert.ok(keptIds.has("msg-pr"), "PR approval request must be kept");
    assert.ok(keptIds.has("msg-qoe"), "QoE architecture note must be kept");
    assert.ok(!keptIds.has("msg-ci-spam"), "CI bot spam must be dropped");
    assert.ok(!keptIds.has("msg-reaction"), "calendar/chat reaction must be dropped");
    assert.ok(!keptIds.has("msg-newsletter"), "marketing newsletter must be dropped");
  } finally {
    await endpoint.close();
  }
});

test("triageItems supports focusTopic filtering for Snowflake OPAL latency", async () => {
  const endpoint = await resolveGlideEndpoint();
  try {
    const res = await triageItems({
      items: REALISTIC_BATCH,
      focusTopic: "Snowflake OPAL latency",
      maxConcurrency: 4,
      glideUrl: endpoint.url
    });

    assert.equal(res.glideAvailable, true);
    assert.equal(res.focusTopic, "Snowflake OPAL latency");
    const qoe = res.kept.find((k) => k.id === "msg-qoe");
    const pr = res.kept.find((k) => k.id === "msg-pr");
    assert.ok(qoe, "QoE / Snowflake OPAL latency item must be kept");
    assert.equal(qoe.topicMatch, "match");
    assert.ok(pr, "PR Snowflake OPAL latency item must be kept");
    assert.equal(pr.topicMatch, "match");
  } finally {
    await endpoint.close();
  }
});

test("parseLoopbackUrl rejects non-loopback and non-http URLs and ignores HTTP_PROXY", async () => {
  assert.throws(
    () => parseLoopbackUrl("https://example.com/v1/systemone"),
    /http:/i
  );
  assert.throws(
    () => parseLoopbackUrl("http://192.168.1.50:11435/v1/systemone"),
    /loopback-only/i
  );
  assert.throws(
    () => parseLoopbackUrl("http://example.com:11435/v1/systemone"),
    /loopback-only/i
  );

  const endpoint = await resolveGlideEndpoint();
  const prevProxy = process.env.HTTP_PROXY;
  process.env.HTTP_PROXY = "http://192.0.2.1:9999";
  try {
    const res = await triageItems({
      items: [REALISTIC_BATCH[0]],
      maxConcurrency: 1,
      glideUrl: endpoint.url
    });
    assert.equal(res.glideAvailable, true);
    assert.equal(res.kept.length, 1);
  } finally {
    if (prevProxy === undefined) {
      delete process.env.HTTP_PROXY;
    } else {
      process.env.HTTP_PROXY = prevProxy;
    }
    await endpoint.close();
  }
});

test("glide_ops.mjs passes node --check syntax validation", () => {
  execFileSync(
    process.execPath,
    ["--check", path.join(__dirname, "glide_ops.mjs")],
    { stdio: "pipe" }
  );
});

test("triageTeamsUnread filters unreadOnly chats via injected listChatsFn", async () => {
  const endpoint = await resolveGlideEndpoint();
  try {
    const res = await triageTeamsUnread({
      listChatsFn: async () => ({
        source: "teams_fixture",
        chats: [
          {
            chatId: "chat-unread",
            title: "URGENT: Prod API 500s",
            lastMessageFrom: "Maya Patel",
            lastMessagePreview: "Need your approval right now to roll back to #481.",
            timestamp: "2026-12-24T03:10:00Z",
            chatType: "group",
            isUnread: true
          },
          {
            chatId: "chat-read",
            title: "Already read thread",
            lastMessageFrom: "Samira",
            lastMessagePreview: "Thanks!",
            timestamp: "2026-12-24T02:00:00Z",
            chatType: "oneOnOne",
            isUnread: false
          }
        ]
      }),
      unreadOnly: true,
      glideUrl: endpoint.url
    });

    assert.equal(res.source, "teams_fixture");
    assert.equal(res.unreadOnlyApplied, true);
    assert.equal(res.unreadMetadataAvailable, true);
    assert.equal(res.tokenSavings.totalItems, 1);
    assert.equal(res.kept.length, 1);
    assert.equal(res.kept[0].id, "chat-unread");
  } finally {
    await endpoint.close();
  }
});

test("triageItems clamps concurrency to 4 slots, scrubs secrets everywhere, and enforces minConfidence", async () => {
  let inFlight = 0;
  let peakInFlight = 0;
  const seenPayloads = [];

  const server = http.createServer((req, res) => {
    const chunks = [];
    req.on("data", (c) => chunks.push(c));
    req.on("end", () => {
      inFlight += 1;
      if (inFlight > peakInFlight) {
        peakInFlight = inFlight;
      }
      const raw = Buffer.concat(chunks).toString("utf8");
      seenPayloads.push(raw);
      setTimeout(() => {
        inFlight -= 1;
        res.writeHead(200, { "Content-Type": "application/json" });
        res.end(
          JSON.stringify({
            answers: {
              priority: { choice: "urgent_action", confidence: 0.1 },
              topic_match: { choice: "match", confidence: 0.1 }
            },
            usage: { input_tokens: 12, output_tokens: 0 }
          })
        );
      }, 60);
    });
  });

  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const { port } = server.address();
  const fakeUrl = `http://127.0.0.1:${port}/v1/systemone`;

  try {
    const bearerTok = ["Bearer", "secret123"].join(" ");
    const skTok = ["sk", "secret12345678901234"].join("-");
    const kvTok = ["api_key", "mysecret999"].join("=");
    const items = Array.from({ length: 8 }, (_, idx) => ({
      id: `item-${idx}-${bearerTok}`,
      from: "Alice",
      subject: `Incident ${idx}`,
      preview: `Payload ${skTok} and ${kvTok}`,
      timestamp: `2026-12-24T00:00:00Z ${kvTok}`
    }));

    const filteredOut = await triageItems({
      items,
      focusTopic: `Review ${bearerTok} ${skTok} ${kvTok}`,
      minConfidence: 0.99,
      maxConcurrency: 8,
      glideUrl: fakeUrl
    });

    assert.equal(filteredOut.glideAvailable, true);
    assert.ok(peakInFlight <= 4, `Expected peakInFlight <= 4, got ${peakInFlight}`);
    assert.equal(filteredOut.kept.length, 0);

    const keptRes = await triageItems({
      items: [items[0]],
      focusTopic: `Review ${bearerTok} ${skTok} ${kvTok}`,
      minConfidence: 0.05,
      maxConcurrency: 4,
      glideUrl: fakeUrl
    });

    assert.equal(keptRes.kept.length, 1);
    const serializedAll = JSON.stringify({ seenPayloads, keptRes });
    assert.ok(!serializedAll.includes("secret123"));
    assert.ok(!serializedAll.includes("secret12345678901234"));
    assert.ok(!serializedAll.includes("mysecret999"));
  } finally {
    await new Promise((resolve) => server.close(resolve));
  }
});

test("triageItems falls back safely on HTTP 200 with empty answers", async () => {
  const server = http.createServer((req, res) => {
    const chunks = [];
    req.on("data", (c) => chunks.push(c));
    req.on("end", () => {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ answers: {}, usage: { input_tokens: 10, output_tokens: 0 } }));
    });
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const { port } = server.address();
  const fakeUrl = `http://127.0.0.1:${port}/v1/systemone`;
  try {
    const res = await triageItems({
      items: [REALISTIC_BATCH[0]],
      maxConcurrency: 1,
      glideUrl: fakeUrl
    });
    assert.equal(res.glideAvailable, false);
    assert.equal(res.kept.length, 1);
    assert.equal(res.kept[0].id, "msg-outage");
    assert.equal(res.kept[0].priority, "urgent_action");
  } finally {
    await new Promise((resolve) => server.close(resolve));
  }
});
