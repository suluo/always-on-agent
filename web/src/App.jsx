import { useEffect, useMemo, useRef, useState } from "react";
import { Background, Handle, MarkerType, Position, ReactFlow } from "@xyflow/react";

const MODULE_TONE = {
  sources: "#7aa2f7",
  inbox: "#64d8e8",
  router: "#f0a36b",
  worker: "#f0a36b",
  outbox: "#5ee1a0",
  human: "#c49bff",
};

const CYCLE = [
  ["ASLEEP", "no tokens"],
  ["EVENT", "durable inbox"],
  ["SESSION", "transcript"],
  ["RUN", "agent loop"],
  ["SAVE", "write state"],
  ["ASLEEP", "repeat"],
];

function RuntimeNode({ data }) {
  return (
    <div className={`rf-node rf-tone-${data.tone} ${data.state || ""}`}>
      <Handle id="t" type="target" position={Position.Top} />
      <Handle id="tb" type="target" position={Position.Bottom} />
      <Handle id="l" type="target" position={Position.Left} />
      <Handle id="tr" type="target" position={Position.Right} />
      <Handle id="b" type="source" position={Position.Bottom} />
      <Handle id="r" type="source" position={Position.Right} />
      <div className="rf-node-top">
        <span>{data.kicker}</span>
        <i className="rf-node-dot" />
      </div>
      <div className="rf-node-value">{data.value}</div>
      <div className="rf-node-label">{data.label}</div>
      <div className="rf-node-sub">{data.sub}</div>
      {data.tags?.length ? (
        <div className="rf-tags">
          {data.tags.map((tag) => <span key={tag}>{tag}</span>)}
        </div>
      ) : null}
    </div>
  );
}

const nodeTypes = { runtime: RuntimeNode };

function ZoneNode({ data }) {
  return <div className="claude-zone"><div className="claude-zone-title">{data.title}</div></div>;
}

function ClaudeNode({ data }) {
  return (
    <div className={`claude-node ${data.orange ? "is-orange" : ""} ${data.state || ""} ${data.user ? "is-user" : ""}`}>
      <Handle id="t" type="target" position={Position.Top} />
      <Handle id="tb" type="target" position={Position.Bottom} />
      <Handle id="l" type="target" position={Position.Left} />
      <Handle id="tr" type="target" position={Position.Right} />
      <Handle id="b" type="source" position={Position.Bottom} />
      <Handle id="r" type="source" position={Position.Right} />
      {data.user ? <div className="claude-avatar" aria-hidden="true"><i /></div> : null}
      <div className="claude-node-title">{data.title}</div>
      {data.sub ? <div className="claude-node-sub">{data.sub}</div> : null}
      {data.value !== undefined ? <div className="claude-node-value">{data.value}</div> : null}
    </div>
  );
}

const heroTypes = { claude: ClaudeNode, zone: ZoneNode };

function heroEdge(id, source, target, sourceHandle, targetHandle, label, options = {}) {
  const color = options.color || "#35322d";
  return {
    id,
    source,
    target,
    sourceHandle,
    targetHandle,
    type: "smoothstep",
    label,
    labelStyle: { fill: "#6f6a61", fontSize: 10, fontWeight: 500 },
    labelBgStyle: { fill: "#f3f1ea", opacity: 0.94 },
    labelBgPadding: [4, 2],
    labelBgBorderRadius: 3,
    style: { stroke: color, strokeWidth: options.width || 1.4, strokeDasharray: options.dashed ? "5 5" : undefined },
    markerStart: options.both ? { type: MarkerType.ArrowClosed, width: 13, height: 13, color } : undefined,
    markerEnd: { type: MarkerType.ArrowClosed, width: 13, height: 13, color },
  };
}

function buildHero(status, activeModules, replaying) {
  const zones = [
    { id: "zone-start", type: "zone", position: { x: 0, y: 0 }, data: { title: "What starts a run" }, style: { width: 300, height: 540 }, draggable: false, selectable: false, zIndex: 0 },
    { id: "zone-run", type: "zone", position: { x: 320, y: 0 }, data: { title: "What a run works with" }, style: { width: 520, height: 540 }, draggable: false, selectable: false, zIndex: 0 },
    { id: "zone-leaves", type: "zone", position: { x: 860, y: 0 }, data: { title: "What leaves a run" }, style: { width: 300, height: 540 }, draggable: false, selectable: false, zIndex: 0 },
  ];
  const nodes = [
    { id: "hero-sources", parentId: "zone-start", extent: "parent", type: "claude", position: { x: 50, y: 70 }, style: { width: 200, height: 74 }, data: { module: "sources", metric: "sources", title: "Webhooks / files", sub: "events / files" } },
    { id: "hero-timers", parentId: "zone-start", extent: "parent", type: "claude", position: { x: 50, y: 185 }, style: { width: 200, height: 74 }, data: { title: "Timers", sub: "fires later · follow-up / schedule" } },
    { id: "hero-inbox", parentId: "zone-start", extent: "parent", type: "claude", position: { x: 50, y: 300 }, style: { width: 200, height: 82 }, data: { module: "inbox", metric: "inbox", orange: true, title: "Event inbox", sub: "starts or resumes" } },
    { id: "hero-session", parentId: "zone-run", extent: "parent", type: "claude", position: { x: 160, y: 105 }, style: { width: 200, height: 72 }, data: { title: "Session", sub: "messages + tool calls" } },
    { id: "hero-run", parentId: "zone-run", extent: "parent", type: "claude", position: { x: 160, y: 245 }, style: { width: 200, height: 94 }, data: { module: "worker", altModules: ["router"], metric: "worker", title: "A run", sub: "in a session" } },
    { id: "hero-memory", parentId: "zone-run", extent: "parent", type: "claude", position: { x: 55, y: 410 }, style: { width: 190, height: 80 }, data: { title: "Memory", sub: "reads / writes what it learned" } },
    { id: "hero-permissions", parentId: "zone-run", extent: "parent", type: "claude", position: { x: 285, y: 410 }, style: { width: 190, height: 80 }, data: { title: "Permissions", sub: "each tool call is checked" } },
    { id: "hero-outbox", parentId: "zone-leaves", extent: "parent", type: "claude", position: { x: 50, y: 300 }, style: { width: 200, height: 82 }, data: { module: "outbox", metric: "outbox", orange: true, title: "Outbox", sub: "sends, or says nothing" } },
    { id: "hero-user", parentId: "zone-leaves", extent: "parent", type: "claude", position: { x: 50, y: 430 }, style: { width: 200, height: 86 }, data: { module: "human", metric: "human", title: "The user", sub: "the answer, as an event", user: true } },
  ];
  const edges = [
    heroEdge("hero-src-inbox", "hero-sources", "hero-inbox", "r", "tr", ""),
    heroEdge("hero-timer-inbox", "hero-timers", "hero-inbox", "b", "t", "Fires later"),
    heroEdge("hero-inbox-run", "hero-inbox", "hero-run", "r", "l", "Starts or resumes", { color: "#b85320", width: 1.8 }),
    heroEdge("hero-session-run", "hero-session", "hero-run", "b", "t", ""),
    heroEdge("hero-run-outbox", "hero-run", "hero-outbox", "r", "l", "Sends, or says nothing", { color: "#b85320", width: 1.8 }),
    heroEdge("hero-run-memory", "hero-run", "hero-memory", "b", "t", "Reads and writes", { both: true }),
    heroEdge("hero-run-permissions", "hero-run", "hero-permissions", "b", "t", "Each tool call is checked"),
    heroEdge("hero-outbox-user", "hero-outbox", "hero-user", "b", "t", "", { color: "#b85320", width: 1.8 }),
    heroEdge("hero-user-inbox", "hero-user", "hero-inbox", "b", "tb", "The answer, as an event", { dashed: false }),
  ];
  const live = new Set(activeModules || []);
  return {
    nodes: nodes.map((node) => {
      const modules = node.data.altModules ? [node.data.module, ...node.data.altModules] : [node.data.module];
      const active = modules.some((m) => m && live.has(m));
      return {
        ...node,
        data: {
          ...node.data,
          value: node.data.metric ? valueForNode(node.data.metric, status) : undefined,
          state: active ? (replaying ? "is-replay" : "is-live") : "",
        },
        zIndex: 2,
      };
    }),
    edges,
    zones,
  };
}

function edge(id, source, target, sourceHandle, targetHandle, label = "") {
  return {
    id,
    source,
    target,
    sourceHandle,
    targetHandle,
    type: "smoothstep",
    label,
    labelStyle: { fill: "#7f8ca3", fontSize: 8 },
    labelBgStyle: { fill: "#0e1520", opacity: 0.88 },
    labelBgPadding: [3, 2],
    labelBgBorderRadius: 3,
    style: { stroke: "#45566f", strokeWidth: 1.4 },
    markerEnd: { type: MarkerType.ArrowClosed, width: 12, height: 12, color: "#65768e" },
  };
}

function baseGraphs() {
  const wake = [
    { id: "sources", position: { x: 10, y: 0 }, data: { module: "sources", tone: "blue", kicker: "EVENT SOURCES", label: "received", sub: "webhook · files · timers" } },
    { id: "handler", position: { x: 220, y: 0 }, data: { tone: "muted", kicker: "HANDLER", value: "HTTP", label: "ack fast", sub: "write · dedupe" } },
    { id: "timers", position: { x: 10, y: 105 }, data: { tone: "purple", kicker: "TIMERS", value: "↻", label: "follow-up · schedule", sub: "deadline / recurrence" } },
    { id: "scheduler", position: { x: 220, y: 105 }, data: { tone: "purple", kicker: "SCHEDULER", value: "poll", label: "due", sub: "fire → inbox" } },
    { id: "inbox", position: { x: 10, y: 210 }, data: { module: "inbox", tone: "teal", kicker: "INBOX", label: "queued", sub: "durable · triage · retry" } },
    { id: "pump", position: { x: 220, y: 210 }, data: { tone: "muted", kicker: "PUMP", value: "batch", label: "claim", sub: "wake Router" } },
  ].map((n) => ({ ...n, type: "runtime", style: { width: 180, height: 108 } }));
  wake[0].data.value = "0";
  wake[4].data.value = "0";
  const wakeEdges = [
    edge("e-src-handler", "sources", "handler", "r", "l", "event"),
    edge("e-timers-scheduler", "timers", "scheduler", "r", "l", "due"),
    edge("e-handler-inbox", "handler", "inbox", "b", "t", "write"),
    edge("e-scheduler-inbox", "scheduler", "inbox", "b", "t", "fire"),
    edge("e-inbox-pump", "inbox", "pump", "r", "l", "batch"),
  ];

  const run = [
    { id: "router", position: { x: 105, y: 0 }, data: { module: "router", tone: "orange", kicker: "ROUTER", label: "single-flight", sub: "pump · act / attach / speculate" } },
    {
      id: "worker",
      position: { x: 105, y: 125 },
      data: {
        module: "worker",
        tone: "orange",
        kicker: "WORKER · FULL TASK",
        label: "running / pool",
        sub: "session · ReAct / plan / workflow",
        tags: ["context", "memory + profile", "policy", "hands"],
      },
    },
  ].map((n, index) => ({ ...n, type: "runtime", style: { width: 200, height: index === 1 ? 150 : 108 } }));
  run[0].data.value = "0";
  run[1].data.value = "0/0";
  const runEdges = [edge("e-router-worker", "router", "worker", "b", "t", "assign")];

  const delivery = [
    { id: "outbox", position: { x: 105, y: 0 }, data: { module: "outbox", tone: "green", kicker: "OUTBOX", label: "pending", sub: "priority · digest · retry" } },
    { id: "dispatcher", position: { x: 105, y: 105 }, data: { tone: "muted", kicker: "DISPATCHER", value: "send", label: "retry", sub: "dedupe · dead letter" } },
    { id: "human", position: { x: 105, y: 210 }, data: { module: "human", tone: "purple", kicker: "HUMAN", label: "approvals", sub: "approve / deny · answer as event" } },
  ].map((n) => ({ ...n, type: "runtime", style: { width: 200, height: 108 } }));
  delivery[0].data.value = "0";
  delivery[2].data.value = "0";
  const deliveryEdges = [
    edge("e-outbox-dispatch", "outbox", "dispatcher", "b", "t", "deliver"),
    edge("e-dispatch-human", "dispatcher", "human", "b", "t", "send"),
  ];

  const overview = [
    { id: "ov-sources", metric: "sources", position: { x: 0, y: 18 }, data: { module: "sources", tone: "blue", kicker: "EVENT SOURCES", label: "webhook · files · timers", sub: "外部事件 / 后台任务" } },
    { id: "ov-timers", position: { x: 0, y: 165 }, data: { tone: "purple", kicker: "TIMERS", value: "↻", label: "follow-up / schedule", sub: "未来意图的持久存储" } },
    { id: "ov-inbox", metric: "inbox", position: { x: 235, y: 80 }, data: { module: "inbox", tone: "teal", kicker: "EVENT INBOX", label: "queued", sub: "durable truth · one active worker" } },
    { id: "ov-worker", metric: "worker", position: { x: 470, y: 80 }, data: { module: "worker", tone: "orange", kicker: "RUN / WORKER", label: "full task", sub: "session · agent loop", tags: ["read", "act"] } },
    { id: "ov-memory", position: { x: 470, y: 245 }, data: { tone: "cyan", kicker: "MEMORY", value: "4", label: "scopes", sub: "instruction · notes · past · progress" } },
    { id: "ov-permissions", position: { x: 705, y: 245 }, data: { tone: "red", kicker: "PERMISSIONS", value: "defer", label: "approval", sub: "high-risk action pauses the run" } },
    { id: "ov-outbox", metric: "outbox", position: { x: 705, y: 80 }, data: { module: "outbox", tone: "green", kicker: "OUTBOX", label: "pending", sub: "what / when / whether to tell" } },
    { id: "ov-user", metric: "human", position: { x: 940, y: 80 }, data: { module: "human", tone: "purple", kicker: "HUMAN", label: "approvals", sub: "approve / deny / reply" } },
  ].map((n) => ({ ...n, type: "runtime", style: { width: 200, height: 116 } }));
  overview.forEach((n) => { if (n.metric) n.data.value = "0"; });
  const overviewEdges = [
    edge("ov-src-inbox", "ov-sources", "ov-inbox", "r", "l", "event"),
    edge("ov-timer-inbox", "ov-timers", "ov-inbox", "r", "l", "due"),
    edge("ov-inbox-worker", "ov-inbox", "ov-worker", "r", "l", "claim"),
    edge("ov-worker-memory", "ov-worker", "ov-memory", "b", "t", "read / write"),
    edge("ov-worker-perm", "ov-worker", "ov-permissions", "b", "t", "defer"),
    edge("ov-worker-outbox", "ov-worker", "ov-outbox", "r", "l", "publish"),
    edge("ov-outbox-user", "ov-outbox", "ov-user", "r", "l", "deliver"),
    edge("ov-perm-user", "ov-permissions", "ov-user", "r", "l", "approval"),
    edge("ov-user-inbox", "ov-user", "ov-inbox", "b", "tb", "reply as event"),
  ];

  return { wake, wakeEdges, run, runEdges, delivery, deliveryEdges, overview, overviewEdges };
}

function valueForNode(id, status) {
  if (!status) return id === "worker" ? "0/0" : "0";
  const counts = status.counts || {};
  const inbox = status.inbox || {};
  const outbox = status.outbox || {};
  const runtime = status.runtime || {};
  const metrics = status.metrics || {};
  if (id === "sources") return String(counts.events ?? 0);
  if (id === "inbox") return String(inbox.queued ?? counts.queued ?? 0);
  if (id === "router") return String(metrics.router_batches ?? 0);
  if (id === "worker") return `${runtime.active_workers ?? 0}/${runtime.pool_size ?? 0}`;
  if (id === "outbox") return String(outbox.pending ?? counts.pending_messages ?? 0);
  if (id === "human") return String(counts.pending_approvals ?? 0);
  return "";
}

function withState(nodes, status, activeModules, replaying) {
  return nodes.map((node) => {
    const module = node.data.module;
    const active = module && activeModules.includes(module);
    return {
      ...node,
      data: {
        ...node.data,
        value: valueForNode(node.data.metric || node.metric || node.id, status) || node.data.value,
        state: active ? (replaying ? "is-replay" : "is-live") : "",
      },
    };
  });
}

function withEdges(edges, nodes, activeModules) {
  const activeIds = new Set(nodes.filter((n) => n.data.module && activeModules.includes(n.data.module)).map((n) => n.id));
  return edges.map((e) => {
    const active = activeIds.has(e.source) || activeIds.has(e.target);
    return active
      ? {
          ...e,
          animated: true,
          style: { stroke: MODULE_TONE[nodes.find((n) => n.id === e.source)?.data.module] || "#6f8bb5", strokeWidth: 1.8 },
          markerEnd: { type: MarkerType.ArrowClosed, width: 12, height: 12, color: "#7aa2f7" },
        }
      : e;
  });
}

function Diagram({ title, subtitle, nodes, edges, status, activeModules, replaying, foot, full = false }) {
  const decoratedNodes = useMemo(
    () => withState(nodes, status, activeModules, replaying),
    [nodes, status, activeModules, replaying],
  );
  const decoratedEdges = useMemo(
    () => withEdges(edges, decoratedNodes, activeModules),
    [edges, decoratedNodes, activeModules],
  );
  return (
    <section className={`rf-card${full ? " rf-card-full" : ""}`}>
      <div className="rf-card-head"><span>{title}</span><small>{subtitle}</small></div>
      <div className="rf-canvas">
        <ReactFlow
          nodes={decoratedNodes}
          edges={decoratedEdges}
          nodeTypes={nodeTypes}
          fitView
          fitViewOptions={{ padding: 0.16 }}
          nodesDraggable={false}
          nodesConnectable={false}
          elementsSelectable={false}
          panOnDrag={false}
          zoomOnScroll={false}
          zoomOnPinch={false}
          preventScrolling={false}
          minZoom={0.5}
          maxZoom={1.4}
        >
          <Background color="#263247" gap={18} size={1} />
        </ReactFlow>
      </div>
      {foot ? <div className="rf-card-foot">{foot}</div> : null}
    </section>
  );
}

function Cycle({ activeModules }) {
  const current = activeModules.includes("inbox")
    ? 1
    : activeModules.includes("worker") || activeModules.includes("router")
      ? 3
      : activeModules.includes("outbox")
        ? 4
        : -1;
  return (
    <div className="rf-cycle">
      <div className="rf-cycle-label">THE CYCLE</div>
      {CYCLE.map(([name, detail], index) => (
        <div className="rf-cycle-item" key={`${name}-${index}`}>
          <div className={`rf-cycle-step ${current === index ? "is-hot" : ""}`}>
            <span>{name}</span>
            <small>{detail}</small>
          </div>
          {index < CYCLE.length - 1 ? <span className="rf-cycle-arrow">→</span> : null}
        </div>
      ))}
      <div className="rf-cycle-note">大部分时间在睡觉；每个 Run 很短，结束后写回状态。</div>
    </div>
  );
}

function LivePanel({ live }) {
  const items = live?.items || [];
  return (
    <div className="rf-live-list">
      {items.length === 0 ? (
        <div className="rf-empty">当前没有正在运行的事件 · Inbox {live?.queued_events ?? 0} queued · Outbox {live?.pending_messages ?? 0} pending</div>
      ) : (
        items.map((item, index) => (
          <div className="rf-live-item" key={`${item.kind}-${item.session_id || item.title}-${index}`}>
            <span className={`rf-live-badge ${item.module}`}>{item.label}</span>
            <div className="rf-live-main">
              <div className="rf-live-title">{item.title}</div>
              <div className="rf-live-detail">{item.detail}</div>
            </div>
            <div className="rf-live-side">
              <b>{item.module === "worker" ? `step ${item.steps}` : item.module === "router" ? "single-flight" : item.status}</b>
              <span>{item.tokens ? `${item.tokens} tokens` : item.profile_id || ""}</span>
            </div>
          </div>
        ))
      )}
    </div>
  );
}

function fmtDuration(start, end) {
  if (!start) return "-";
  const seconds = Math.max(0, ((end ? new Date(end) : new Date()) - new Date(start)) / 1000);
  if (!Number.isFinite(seconds)) return "-";
  return seconds < 60 ? `${seconds.toFixed(1)}s` : `${(seconds / 60).toFixed(1)}m`;
}

function RunHistory({ runs }) {
  return (
    <section className="rf-history-section" id="run-history">
      <div className="rf-section-head">
        <h2>运行历史</h2>
        <span>{runs.length}</span>
        <small>Router / Worker 的每次 Run · 每 2 秒刷新</small>
      </div>
      <div className="rf-history-wrap">
        <table className="rf-history">
          <thead>
            <tr><th>开始 / 耗时</th><th>状态</th><th>角色 / Profile</th><th>任务 / 触发</th><th>步骤</th><th>结果</th></tr>
          </thead>
          <tbody>
            {runs.length === 0 ? (
              <tr><td colSpan="6" className="rf-history-empty">还没有运行记录</td></tr>
            ) : runs.slice(0, 24).map((run) => (
              <tr key={run.id}>
                <td><b>{fmtTime(run.started_at)}</b><small>{fmtDuration(run.started_at, run.ended_at)}</small></td>
                <td><span className={`rf-run-status ${run.status}`}>{run.status}</span></td>
                <td><b>{run.session_role || run.role || "-"}</b><small>{run.profile_id || "-"}</small></td>
                <td><span className="rf-history-task">{run.task_title || run.trigger_text || "-"}</span><small>{run.trigger_source || "-"} · {run.session_id || "-"}</small></td>
                <td><b>{run.steps || 0}</b><small>{Number(run.tokens_in || 0) + Number(run.tokens_out || 0)} tokens</small></td>
                <td><span className="rf-history-outcome">{run.outcome || run.error || "-"}</span></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function fmtTime(value) {
  if (!value) return "";
  const date = new Date(value);
  return date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function App() {
  const [status, setStatus] = useState(null);
  const [live, setLive] = useState({ modules: [], items: [] });
  const [events, setEvents] = useState([]);
  const [runs, setRuns] = useState([]);
  const [selected, setSelected] = useState("");
  const [steps, setSteps] = useState([]);
  const [index, setIndex] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [loadingReplay, setLoadingReplay] = useState(false);
  const [error, setError] = useState("");
  const initialReplay = useRef(new URLSearchParams(window.location.search).get("replay") || "");

  const graphs = useMemo(baseGraphs, []);
  const replaying = Boolean(selected);
  const replayModule = replaying && steps.length ? steps[Math.min(index, steps.length - 1)]?.module : null;
  const activeModules = replaying && replayModule ? [replayModule] : live?.modules || [];
  const hero = useMemo(() => buildHero(status, activeModules, replaying), [status, activeModules, replaying]);

  useEffect(() => {
    let cancelled = false;
    const load = async () => {
      try {
        const [s, l, history] = await Promise.all([
          fetch("/api/status", { cache: "no-store" }).then((r) => r.json()),
          fetch("/api/runtime/live", { cache: "no-store" }).then((r) => r.json()),
          fetch("/api/runs?limit=30", { cache: "no-store" }).then((r) => r.json()),
        ]);
        if (!cancelled) {
          setStatus(s);
          setLive(l);
          setRuns(history.runs || []);
          setError("");
        }
      } catch (err) {
        if (!cancelled) setError(`实时状态加载失败：${err}`);
      }
    };
    load();
    const timer = setInterval(() => { if (!document.hidden) load(); }, 2000);
    return () => { cancelled = true; clearInterval(timer); };
  }, []);

  useEffect(() => {
    fetch("/api/replay/events", { cache: "no-store" })
      .then((r) => r.json())
      .then((data) => {
        setEvents(data.events || []);
        if (initialReplay.current) {
          setSelected(initialReplay.current);
        }
      })
      .catch((err) => setError(`回放列表加载失败：${err}`));
  }, []);

  useEffect(() => {
    if (!selected) {
      setSteps([]);
      setIndex(0);
      setPlaying(false);
      return;
    }
    let cancelled = false;
    setLoadingReplay(true);
    setPlaying(false);
    fetch(`/api/replay/events/${encodeURIComponent(selected)}`, { cache: "no-store" })
      .then((r) => r.json())
      .then((data) => {
        if (cancelled) return;
        setSteps(data.steps || []);
        setIndex(0);
      })
      .catch((err) => { if (!cancelled) setError(`回放加载失败：${err}`); })
      .finally(() => { if (!cancelled) setLoadingReplay(false); });
    return () => { cancelled = true; };
  }, [selected]);

  useEffect(() => {
    if (!playing) return undefined;
    const timer = setInterval(() => {
      setIndex((current) => {
        if (current >= steps.length - 1) {
          setPlaying(false);
          return current;
        }
        return current + 1;
      });
    }, 900);
    return () => clearInterval(timer);
  }, [playing, steps.length]);

  const currentStep = steps[Math.min(index, Math.max(0, steps.length - 1))];
  const selectReplay = (event) => {
    const value = event.target.value;
    setSelected(value);
    if (value) {
      const url = new URL(window.location.href);
      url.searchParams.set("replay", value);
      window.history.replaceState({}, "", url);
    } else {
      const url = new URL(window.location.href);
      url.searchParams.delete("replay");
      window.history.replaceState({}, "", url);
    }
  };
  const changeIndex = (next) => {
    setPlaying(false);
    setIndex(Math.max(0, Math.min(steps.length - 1, next)));
  };

  if (!status && !error) {
    return <div className="rf-loading">正在连接 Runtime…</div>;
  }

  return (
    <div className="rf-app">
      {error ? <div className="rf-error">{error}</div> : null}
      {(status?.counts?.pending_approvals || 0) > 0 ? (
        <a className="rf-approval-notice" href="/outbox"><b>{status.counts.pending_approvals}</b> 个操作等待确认 · 高风险工具已暂停 <span>去处理 →</span></a>
      ) : null}
      <div className="rf-topline">
        <div><span className="rf-eyebrow">RUNTIME / HOW EVERYTHING FITS TOGETHER</span><h2>五个 primitive，一个循环</h2></div>
        <div className="rf-live-pill"><i />LIVE · {activeModules.length ? activeModules.join(" → ") : "idle"}</div>
      </div>
      <section className="rf-hero-card">
        <div className="rf-hero-head">
          <div><h3>How everything fits together</h3><p>Run 是短暂的；事件、记忆、权限、投递和人的回复把多次 Run 连成一个 always-on 循环。</p></div>
          <span>Claude always-on agent 参考结构</span>
        </div>
        <div className="rf-hero-canvas">
          <ReactFlow
            nodes={[...hero.zones, ...hero.nodes]}
            edges={hero.edges}
            nodeTypes={heroTypes}
            fitView
            fitViewOptions={{ padding: 0.05 }}
            nodesDraggable={false}
            nodesConnectable={false}
            elementsSelectable={false}
            panOnDrag={false}
            zoomOnScroll={false}
            zoomOnPinch={false}
            preventScrolling={false}
            minZoom={0.35}
            maxZoom={1.4}
          />
        </div>
        <div className="rf-hero-foot">Sources / Timers → Inbox → Run → Memory + Permissions + Outbox → Human → 新事件回到 Inbox。A run 也可以设置 follow-up timer 让自己稍后再醒；五个 primitive 不必是五个微服务。</div>
      </section>

      <div className="rf-toolbar">
        <div className="rf-toolbar-title"><strong>历史回放</strong><span>只读模拟 · 不重新执行模型或工具</span></div>
        <div className="rf-controls">
          <select value={selected} onChange={selectReplay} aria-label="选择历史事件">
            <option value="">LIVE · 实时状态</option>
            {events.map((event) => (
              <option key={event.id} value={event.id}>
                {fmtTime(event.created_at)} · {event.status} · {event.source} · {event.text.slice(0, 40)}
              </option>
            ))}
          </select>
          <button type="button" onClick={() => changeIndex(0)} disabled={!replaying || !steps.length}>⏮</button>
          <button type="button" onClick={() => changeIndex(index - 1)} disabled={!replaying || index <= 0}>◀</button>
          <button type="button" className="rf-play" onClick={() => setPlaying((v) => !v)} disabled={!replaying || !steps.length}>{playing ? "⏸ 暂停" : "▶ 播放"}</button>
          <button type="button" onClick={() => changeIndex(index + 1)} disabled={!replaying || index >= steps.length - 1}>▶|</button>
          <span className="rf-replay-status">
            {loadingReplay ? "加载回放…" : replaying ? `STEP ${steps.length ? index + 1 : 0} / ${steps.length} · ${replayModule || "-"}` : "LIVE · 实时状态"}
          </span>
        </div>
        <div className="rf-progress"><span style={{ width: replaying && steps.length ? `${((index + 1) / steps.length) * 100}%` : "0%" }} /></div>
        <div className="rf-replay-detail">
          {replaying && currentStep ? <><b>{currentStep.label}</b><span>{currentStep.detail}</span></> : <span>选择一个历史事件，按 Play / 上一步 / 下一步点亮对应模块。</span>}
        </div>
      </div>

      <section className="rf-live-section">
        <div className="rf-section-head"><h2>实时执行</h2><span>{live?.items?.length || 0}</span><small>当前事件走到了哪个模块；每 2 秒刷新</small></div>
        <LivePanel live={live} />
      </section>

      <RunHistory runs={runs} />

      <div className="rf-footer">
        <span>React Flow · multi-diagram runtime view</span>
        <span><a href="/assets/runtime.png">静态架构图</a> · <a href="https://github.com/suluo/always-on-agent/blob/main/docs/architecture.md">设计文档</a></span>
      </div>
    </div>
  );
}

export default App;
