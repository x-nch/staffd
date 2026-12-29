// allow: SIZE_OK — force simulation, pointer gestures, and SVG rendering share one lifecycle.
import { useEffect, useMemo, useRef, useState } from "react";
import type {
  KeyboardEvent as ReactKeyboardEvent,
  PointerEvent as ReactPointerEvent,
  WheelEvent as ReactWheelEvent,
} from "react";
import {
  forceCenter,
  forceCollide,
  forceLink,
  forceManyBody,
  forceSimulation,
  forceX,
  forceY,
} from "d3-force";
import type { Simulation, SimulationLinkDatum, SimulationNodeDatum } from "d3-force";
import { RotateCcw } from "lucide-react";
import { api } from "../api";
import type {
  GraphEdgeKind,
  GraphModelRole,
  GraphNode,
  GraphNodeKind,
  GraphResponse,
  GraphHealthResponse,
  CircuitEndpointHealth,
  JobsResponse,
  JobTraceResponse,
  TraceTurn,
} from "../api";
import { useAuth } from "../auth/AuthContext";
import { Button } from "../components/Button";
import { PageHeader } from "../components/PageHeader";
import { Segmented } from "../components/Segmented";
import { EmptyState, ErrorPanel, Panel } from "../components/StateViews";
import { useResource, type ResourceState } from "../lib/hooks";

interface GraphSimulationNode extends GraphNode, SimulationNodeDatum {
  x: number;
  y: number;
}

interface GraphSimulationLink extends SimulationLinkDatum<GraphSimulationNode> {
  kind: GraphEdgeKind;
}

interface Point {
  x: number;
  y: number;
}

interface ViewTransform extends Point {
  k: number;
}

interface GraphLayout {
  nodes: GraphSimulationNode[];
  edges: GraphSimulationLink[];
  byId: Map<string, GraphSimulationNode>;
  targets: Map<string, Point>;
}

interface ResolvedModelRole {
  name: string;
  spec: GraphModelRole;
}

interface RoutingRow {
  node: GraphNode;
  chain: ResolvedModelRole[];
  primary: ResolvedModelRole;
}

const WIDTH = 1000;
const HEIGHT = 700;
const CENTER = { x: WIDTH / 2, y: HEIGHT / 2 } as const;
const INITIAL_TRANSFORM = { x: 0, y: 0, k: 1 } as const satisfies ViewTransform;
const NODE_RADII: Record<GraphNodeKind, number> = {
  supervisor: 9,
  staff: 5,
  pod: 7,
  assistant: 5,
  approval: 6,
};
const NODE_CHARGE: Record<GraphNodeKind, number> = {
  supervisor: -320,
  staff: -95,
  pod: -190,
  assistant: -120,
  approval: -120,
};
const LEGEND_KINDS = ["supervisor", "staff", "pod", "assistant", "approval"] as const;

/* ------------------------------------------------------------------ */
/* Pipeline overlay definitions                                       */
/* ------------------------------------------------------------------ */

/** One step in a pod pipeline: its screen position and the role it plays. */
interface PipelineRole {
  id: string;
  label: string;
  /** Tooltip text explaining the role's part in the pipe. */
  role: string;
  x: number;
  y: number;
}

/** A pod's logical pipeline DAG, independent of the force-directed topology. */
interface PipelineDef {
  id: string;
  title: string;
  roles: PipelineRole[];
  /** Edge list; omitted for pods drawn as a simplified note (revenue/cs). */
  edges?: [string, string][];
  /** Node id whose join carries the retry loop (eng_pod: qa). */
  retryNode?: string;
  retryTarget?: string;
  /** Simplified one-line form for pods drawn as a note instead of a DAG. */
  line?: string;
}

/** eng_pod: architect fans out to frontend/backend/ml_prompt, which join at
 *  qa, then secops, sre, reviewer. Failed qa/secops retry via architect (cap 2). */
const ENG_PIPELINE: PipelineDef = {
  id: "eng",
  title: "eng_pod pipeline",
  roles: [
    { id: "architect", label: "architect", role: "Splits the spec into frontend, backend and ml_prompt work.", x: 30, y: 45 },
    { id: "frontend", label: "frontend", role: "Implements the frontend slice of the spec.", x: 85, y: 15 },
    { id: "backend", label: "backend", role: "Implements the backend slice of the spec.", x: 85, y: 45 },
    { id: "ml_prompt", label: "ml_prompt", role: "Implements the ML/prompt slice of the spec.", x: 85, y: 75 },
    { id: "qa", label: "qa", role: "Runs acceptance tests; PASS or FAIL with evidence. Failed qa/secops retry via architect (cap 2).", x: 135, y: 45 },
    { id: "secops", label: "secops", role: "Reviews changes read-only for security and secret leaks.", x: 170, y: 45 },
    { id: "sre", label: "sre", role: "Verifies runtime readiness; approval-gated service restarts.", x: 195, y: 45 },
    { id: "reviewer", label: "reviewer", role: "Critiques work; APPROVE or CHANGES NEEDED.", x: 220, y: 45 },
  ],
  edges: [
    ["architect", "frontend"],
    ["architect", "backend"],
    ["architect", "ml_prompt"],
    ["frontend", "qa"],
    ["backend", "qa"],
    ["ml_prompt", "qa"],
    ["qa", "secops"],
    ["secops", "sre"],
    ["sre", "reviewer"],
  ],
  retryNode: "qa",
};

/** revenue_pod: intent_miner fans out to persona_researcher/partner_affiliate,
 *  then personalizer, sdr, deal_copilot. Drawn as a simplified note. */
const REVENUE_PIPELINE: PipelineDef = {
  id: "revenue",
  title: "revenue_pod pipeline",
  line: "intent_miner → {persona_researcher, partner_affiliate} → personalizer → sdr → deal_copilot",
  roles: [
    { id: "intent_miner", label: "intent_miner", role: "Finds buying-intent signals and records them in the CRM.", x: 0, y: 0 },
    { id: "persona_researcher", label: "persona_researcher", role: "Researches prospects from public sources.", x: 0, y: 0 },
    { id: "partner_affiliate", label: "partner_affiliate", role: "Finds ecosystem, affiliate and investor partners.", x: 0, y: 0 },
    { id: "personalizer", label: "personalizer", role: "Drafts hyper-personalized outreach for human approval.", x: 0, y: 0 },
    { id: "sdr", label: "sdr", role: "Triages inbound, drafts replies, proposes calendar slots.", x: 0, y: 0 },
    { id: "deal_copilot", label: "deal_copilot", role: "Supports enterprise deals with demo plans and ROI models.", x: 0, y: 0 },
  ],
};

/** growth_pod: market_intel fans out to seo_docs/media, which join at
 *  brand_guard, then social, growth_paid. Failed brand_guard retries via
 *  market_intel (cap 2), matching pod_graphs/growth.py. */
const GROWTH_PIPELINE: PipelineDef = {
  id: "growth",
  title: "growth_pod pipeline",
  roles: [
    { id: "market_intel", label: "market_intel", role: "Research markets, competitors, pricing and trends with cited sources.", x: 30, y: 45 },
    { id: "seo_docs", label: "seo_docs", role: "Draft SEO and documentation content from market intel; never publish.", x: 85, y: 15 },
    { id: "media", label: "media", role: "Write video, audio and visual scripts or asset briefs; never render heavy media.", x: 85, y: 75 },
    { id: "brand_guard", label: "brand_guard", role: "Gate drafts for brand voice and factual consistency; verdict PASS or FAIL. Failing gate retries via market_intel (cap 2).", x: 135, y: 45 },
    { id: "social", label: "social", role: "Draft social and community posts for human review; never post or message.", x: 175, y: 45 },
    { id: "growth_paid", label: "growth_paid", role: "Analyse conversion and paid growth; draft campaigns; never touch ad accounts.", x: 220, y: 45 },
  ],
  edges: [
    ["market_intel", "seo_docs"],
    ["market_intel", "media"],
    ["seo_docs", "brand_guard"],
    ["media", "brand_guard"],
    ["brand_guard", "social"],
    ["social", "growth_paid"],
  ],
  retryNode: "brand_guard",
  retryTarget: "market_intel",
};

/** cs_pod: onboarding → support → health_upsell. Drawn as a simplified note. */
const CS_PIPELINE: PipelineDef = {
  id: "cs",
  title: "cs_pod pipeline",
  line: "onboarding → support → health_upsell",
  roles: [
    { id: "onboarding", label: "onboarding", role: "Builds onboarding checklists and first-week messages.", x: 0, y: 0 },
    { id: "support", label: "support", role: "Triage support mail, drafts replies and logs ticket activity.", x: 0, y: 0 },
    { id: "health_upsell", label: "health_upsell", role: "Scores customer health and suggests upsell/care actions.", x: 0, y: 0 },
  ],
};

const PIPELINES: PipelineDef[] = [ENG_PIPELINE, GROWTH_PIPELINE, REVENUE_PIPELINE, CS_PIPELINE];

function ringPoint(index: number, total: number, center: Point, radius: number): Point {
  const angle = -Math.PI / 2 + (index * Math.PI * 2) / Math.max(total, 1);
  return { x: center.x + Math.cos(angle) * radius, y: center.y + Math.sin(angle) * radius };
}

function createLayout(data: GraphResponse): GraphLayout {
  const targets = new Map<string, Point>();
  const pods = data.nodes.filter((node) => node.kind === "pod");
  const podCenters = new Map<string, Point>();
  for (const [index, pod] of pods.entries()) {
    const center = ringPoint(index, pods.length, CENTER, 185);
    podCenters.set(pod.id, center);
    targets.set(pod.id, center);
  }
  targets.set("supervisor", CENTER);
  targets.set("assistant", { x: 810, y: CENTER.y });
  targets.set("approval", { x: 190, y: CENTER.y });

  const independentStaff = data.nodes.filter((node) => node.kind === "staff" && node.pod === null);
  for (const [index, node] of independentStaff.entries()) {
    targets.set(node.id, ringPoint(index, independentStaff.length, CENTER, 285));
  }
  for (const pod of pods) {
    const center = podCenters.get(pod.id) ?? CENTER;
    const members = data.nodes.filter((node) => node.kind === "staff" && node.pod === pod.id);
    for (const [index, member] of members.entries()) {
      targets.set(member.id, ringPoint(index, members.length, center, 72));
    }
  }

  const nodes = data.nodes.map((node) => {
    const target = targets.get(node.id) ?? CENTER;
    return { ...node, x: target.x, y: target.y };
  });
  return {
    nodes,
    edges: data.edges.map((edge) => ({ ...edge })),
    byId: new Map(nodes.map((node) => [node.id, node])),
    targets,
  };
}

type SimulationEndpoint = GraphSimulationLink["source"];

function endpointId(endpoint: SimulationEndpoint): string {
  return typeof endpoint === "object" ? endpoint.id : String(endpoint);
}

function endpointNode(
  endpoint: SimulationEndpoint,
  byId: Map<string, GraphSimulationNode>,
): GraphSimulationNode | undefined {
  return typeof endpoint === "object" ? endpoint : byId.get(String(endpoint));
}

function edgeKey(edge: {
  source: SimulationEndpoint;
  target: SimulationEndpoint;
  kind: GraphEdgeKind;
}): string {
  return `${endpointId(edge.source)}->${endpointId(edge.target)}:${edge.kind}`;
}

function svgPoint(svg: SVGSVGElement, clientX: number, clientY: number): Point | null {
  const matrix = svg.getScreenCTM();
  if (matrix === null) return null;
  const point = svg.createSVGPoint();
  point.x = clientX;
  point.y = clientY;
  return point.matrixTransform(matrix.inverse());
}

function resolveModelChain(
  roleName: string,
  modelRoles: GraphResponse["model_roles"],
): ResolvedModelRole[] {
  const chain: ResolvedModelRole[] = [];
  const queue = [roleName];
  const visited = new Set<string>();
  for (let index = 0; index < queue.length; index += 1) {
    const name = queue[index];
    if (name === undefined || visited.has(name)) continue;
    visited.add(name);
    const spec = modelRoles[name];
    if (spec === undefined) continue;
    chain.push({ name, spec });
    queue.push(...spec.fallback);
  }
  return chain;
}

function routingRows(data: GraphResponse): RoutingRow[] {
  return data.nodes.flatMap((node) => {
    if ((node.kind !== "staff" && node.kind !== "pod") || node.model_role === null) return [];
    const chain = resolveModelChain(node.model_role, data.model_roles);
    const primary = chain[0];
    return primary === undefined ? [] : [{ node, chain, primary }];
  });
}

function nodeTooltip(node: GraphNode, modelRoles: GraphResponse["model_roles"]): string {
  const lines = [`kind: ${node.kind}`, `mission: ${node.mission}`];
  if ((node.kind === "staff" || node.kind === "pod") && node.model_role !== null) {
    const spec = modelRoles[node.model_role];
    lines.push(`model_role: ${node.model_role}`);
    lines.push(`model: ${spec?.model ?? "unavailable"}`);
  }
  return lines.join("\n");
}

function positionStrength(node: GraphSimulationNode): number {
  if (node.kind === "supervisor") return 0.24;
  return node.kind === "pod" ? 0.085 : 0.045;
}

interface GraphCanvasProps {
  layout: GraphLayout;
  selectedId: string | null;
  onSelect: (id: string | null) => void;
  resetVersion: number;
  modelRoles: GraphResponse["model_roles"];
  /** Visit count per node id from the job trace; traced nodes get a ring + badge. */
  visitCounts: Map<string, number>;
  /** Consecutive (from, to) node id pairs for the traversal path overlay. */
  tracePath: readonly [string, string][];
}

function GraphCanvas({
  layout,
  selectedId,
  onSelect,
  resetVersion,
  modelRoles,
  visitCounts,
  tracePath,
}: GraphCanvasProps) {
  const svgRef = useRef<SVGSVGElement | null>(null);
  const simulationRef = useRef<Simulation<GraphSimulationNode, GraphSimulationLink> | null>(null);
  const nodeRefs = useRef(new Map<string, SVGGElement>());
  const edgeRefs = useRef(new Map<string, SVGLineElement>());
  const tracePathRefs = useRef(new Map<string, SVGLineElement>());
  const dragRef = useRef<{ pointerId: number; nodeId: string } | null>(null);
  const panRef = useRef<{ pointerId: number; start: Point; origin: ViewTransform } | null>(null);
  const [hoveredId, setHoveredId] = useState<string | null>(null);
  const [transform, setTransform] = useState<ViewTransform>(INITIAL_TRANSFORM);

  useEffect(() => {
    setTransform(INITIAL_TRANSFORM);
  }, [resetVersion]);

  useEffect(() => {
    const simulation = forceSimulation<GraphSimulationNode, GraphSimulationLink>(layout.nodes)
      .force(
        "link",
        forceLink<GraphSimulationNode, GraphSimulationLink>(layout.edges)
          .id((node) => node.id)
          .distance((edge) => (edge.kind === "member" ? 52 : 112)),
      )
      .force("charge", forceManyBody<GraphSimulationNode>().strength((node) => NODE_CHARGE[node.kind]))
      .force("collide", forceCollide<GraphSimulationNode>().radius((node) => 20 + node.label.length * 3.5))
      .force("center", forceCenter<GraphSimulationNode>(CENTER.x, CENTER.y))
      .force(
        "x",
        forceX<GraphSimulationNode>((node) => layout.targets.get(node.id)?.x ?? CENTER.x).strength(
          positionStrength,
        ),
      )
      .force(
        "y",
        forceY<GraphSimulationNode>((node) => layout.targets.get(node.id)?.y ?? CENTER.y).strength(
          positionStrength,
        ),
      )
      .alphaDecay(0.035);
    simulationRef.current = simulation;

    const updatePositions = (): void => {
      for (const node of layout.nodes) {
        nodeRefs.current.get(node.id)?.setAttribute("transform", `translate(${node.x},${node.y})`);
      }
      for (const edge of layout.edges) {
        const line = edgeRefs.current.get(edgeKey(edge));
        const source = endpointNode(edge.source, layout.byId);
        const target = endpointNode(edge.target, layout.byId);
        if (line === undefined || source === undefined || target === undefined) continue;
        line.setAttribute("x1", String(source.x));
        line.setAttribute("y1", String(source.y));
        line.setAttribute("x2", String(target.x));
        line.setAttribute("y2", String(target.y));
      }
      for (const [fromId, toId] of tracePath) {
        const key = `${fromId}->${toId}`;
        const line = tracePathRefs.current.get(key);
        const source = layout.byId.get(fromId);
        const target = layout.byId.get(toId);
        if (line === undefined || source === undefined || target === undefined) continue;
        line.setAttribute("x1", String(source.x));
        line.setAttribute("y1", String(source.y));
        line.setAttribute("x2", String(target.x));
        line.setAttribute("y2", String(target.y));
      }
    };
    simulation.on("tick.graph", updatePositions).on("end.graph", () => simulation.stop());
    updatePositions();
    return () => {
      simulation.stop();
      if (simulationRef.current === simulation) simulationRef.current = null;
    };
  }, [layout]);

  const startDrag = (event: ReactPointerEvent<SVGCircleElement>, nodeId: string): void => {
    const node = simulationRef.current?.nodes().find((candidate) => candidate.id === nodeId);
    const svg = svgRef.current;
    if (node === undefined || svg === null) return;
    event.preventDefault();
    event.stopPropagation();
    event.currentTarget.setPointerCapture(event.pointerId);
    dragRef.current = { pointerId: event.pointerId, nodeId };
    node.fx = node.x;
    node.fy = node.y;
    setHoveredId(nodeId);
    simulationRef.current?.alphaTarget(0.18).restart();
  };

  const moveDrag = (event: ReactPointerEvent<SVGCircleElement>, nodeId: string): void => {
    const drag = dragRef.current;
    const svg = svgRef.current;
    if (drag === null || drag.pointerId !== event.pointerId || drag.nodeId !== nodeId || svg === null) {
      return;
    }
    const view = svgPoint(svg, event.clientX, event.clientY);
    const node = simulationRef.current?.nodes().find((candidate) => candidate.id === nodeId);
    if (view === null || node === undefined) return;
    node.fx = (view.x - transform.x) / transform.k;
    node.fy = (view.y - transform.y) / transform.k;
  };

  const endDrag = (event: ReactPointerEvent<SVGCircleElement>, nodeId: string): void => {
    const drag = dragRef.current;
    if (drag === null || drag.pointerId !== event.pointerId || drag.nodeId !== nodeId) return;
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId);
    }
    const node = simulationRef.current?.nodes().find((candidate) => candidate.id === nodeId);
    if (node !== undefined) {
      node.fx = null;
      node.fy = null;
    }
    dragRef.current = null;
    simulationRef.current?.alphaTarget(0).restart();
  };

  const startPan = (event: ReactPointerEvent<SVGRectElement>): void => {
    const svg = svgRef.current;
    if (svg === null) return;
    const start = svgPoint(svg, event.clientX, event.clientY);
    if (start === null) return;
    event.preventDefault();
    event.currentTarget.setPointerCapture(event.pointerId);
    panRef.current = { pointerId: event.pointerId, start, origin: transform };
  };

  const movePan = (event: ReactPointerEvent<SVGRectElement>): void => {
    const pan = panRef.current;
    const svg = svgRef.current;
    if (pan === null || pan.pointerId !== event.pointerId || svg === null) return;
    const current = svgPoint(svg, event.clientX, event.clientY);
    if (current === null) return;
    setTransform({
      x: pan.origin.x + current.x - pan.start.x,
      y: pan.origin.y + current.y - pan.start.y,
      k: pan.origin.k,
    });
  };

  const endPan = (event: ReactPointerEvent<SVGRectElement>): void => {
    if (panRef.current?.pointerId !== event.pointerId) return;
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId);
    }
    panRef.current = null;
  };

  const zoom = (event: ReactWheelEvent<SVGSVGElement>): void => {
    const svg = svgRef.current;
    if (svg === null) return;
    const view = svgPoint(svg, event.clientX, event.clientY);
    if (view === null) return;
    event.preventDefault();
    setTransform((current) => {
      const k = Math.min(3.5, Math.max(0.45, current.k * Math.exp(-event.deltaY * 0.0015)));
      const worldX = (view.x - current.x) / current.k;
      const worldY = (view.y - current.y) / current.k;
      return { x: view.x - worldX * k, y: view.y - worldY * k, k };
    });
  };

  const selectWithKeyboard = (event: ReactKeyboardEvent<SVGGElement>, node: GraphNode): void => {
    if (node.kind !== "staff" && node.kind !== "pod") return;
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      onSelect(node.id);
    }
  };

  return (
    <div className="graph-canvas">
      <svg
        ref={svgRef}
        className="graph-canvas__svg"
        viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
        role="img"
        aria-label="staffd agent topology"
        onWheel={zoom}
      >
        <rect
          className="graph-canvas__background"
          width={WIDTH}
          height={HEIGHT}
          onPointerDown={startPan}
          onPointerMove={movePan}
          onPointerUp={endPan}
          onPointerCancel={endPan}
          onClick={() => onSelect(null)}
        />
        <g transform={`translate(${transform.x},${transform.y}) scale(${transform.k})`}>
          {layout.edges.map((edge) => {
            const key = edgeKey(edge);
            const source = endpointNode(edge.source, layout.byId);
            const target = endpointNode(edge.target, layout.byId);
            const incident = hoveredId !== null && (endpointId(edge.source) === hoveredId || endpointId(edge.target) === hoveredId);
            const dimmed = hoveredId !== null && !incident;
            return (
              <line
                key={key}
                ref={(element) => {
                  if (element === null) edgeRefs.current.delete(key);
                  else edgeRefs.current.set(key, element);
                }}
                className={`graph-edge graph-edge--${edge.kind}${incident ? " graph-edge--active" : ""}${dimmed ? " graph-edge--dim" : ""}`}
                x1={source?.x ?? 0}
                y1={source?.y ?? 0}
                x2={target?.x ?? 0}
                y2={target?.y ?? 0}
              />
            );
          })}
          {tracePath.map(([fromId, toId]) => {
            const key = `${fromId}->${toId}`;
            const source = layout.byId.get(fromId);
            const target = layout.byId.get(toId);
            return (
              <line
                key={key}
                ref={(element) => {
                  if (element === null) tracePathRefs.current.delete(key);
                  else tracePathRefs.current.set(key, element);
                }}
                className="graph-trace-path"
                x1={source?.x ?? 0}
                y1={source?.y ?? 0}
                x2={target?.x ?? 0}
                y2={target?.y ?? 0}
              />
            );
          })}
          {layout.nodes.map((node) => {
            const selectable = node.kind === "staff" || node.kind === "pod";
            const connected = hoveredId !== null && layout.edges.some((edge) => {
              if (endpointId(edge.source) !== hoveredId && endpointId(edge.target) !== hoveredId) return false;
              return endpointId(edge.source) === node.id || endpointId(edge.target) === node.id;
            });
            const dimmed = hoveredId !== null && node.id !== hoveredId && !connected;
            const active = node.id === hoveredId || node.id === selectedId;
            const visited = visitCounts.get(node.id) ?? 0;
            const traced = visited > 0;
            return (
              <g
                key={node.id}
                ref={(element) => {
                  if (element === null) nodeRefs.current.delete(node.id);
                  else nodeRefs.current.set(node.id, element);
                }}
                className={`graph-node graph-node--${node.kind}${traced ? " graph-node--traced" : ""}${active ? " graph-node--active" : ""}${dimmed ? " graph-node--dim" : ""}`}
                transform={`translate(${node.x},${node.y})`}
                role={selectable ? "button" : undefined}
                tabIndex={selectable ? 0 : undefined}
                aria-label={selectable ? `Inspect ${node.label}` : undefined}
                onClick={(event) => {
                  event.stopPropagation();
                  if (selectable) onSelect(node.id);
                }}
                onKeyDown={(event) => selectWithKeyboard(event, node)}
                onPointerEnter={() => setHoveredId(node.id)}
                onPointerLeave={() => setHoveredId(null)}
              >
                <title>{nodeTooltip(node, modelRoles)}</title>
                <circle
                  className="graph-node__circle"
                  r={NODE_RADII[node.kind]}
                  onPointerDown={(event) => startDrag(event, node.id)}
                  onPointerMove={(event) => moveDrag(event, node.id)}
                  onPointerUp={(event) => endDrag(event, node.id)}
                  onPointerCancel={(event) => endDrag(event, node.id)}
                />
                <text className="graph-node__label" x={13} y={4}>
                  {node.label}
                </text>
                {traced && (
                  <g className="graph-trace-badge-group" aria-label={`${visited} visit${visited === 1 ? "" : "s"}`}>
                    <circle
                      className="graph-trace-badge"
                      cx={NODE_RADII[node.kind] + 8}
                      cy={-NODE_RADII[node.kind] - 8}
                      r={6}
                    />
                    <text
                      className="graph-trace-badge__count"
                      x={NODE_RADII[node.kind] + 8}
                      y={-NODE_RADII[node.kind] - 8}
                    >
                      {visited}
                    </text>
                  </g>
                )}
              </g>
            );
          })}
        </g>
      </svg>
    </div>
  );
}

function LocalBadge() {
  return <span className="graph-local">local</span>;
}

function FallbackRoles({ chain }: { chain: ResolvedModelRole[] }) {
  return (
    <div className="graph-fallbacks">
      {chain.map((role) => (
        <span key={role.name} className="graph-fallback mono">
          <span>{role.name}</span>
          <span className="muted">{role.spec.model}</span>
          {role.spec.local_only && <LocalBadge />}
        </span>
      ))}
    </div>
  );
}

function ModelRoutingPanel({ data, selected }: { data: GraphResponse; selected: GraphNode | null }) {
  const rows = useMemo(() => routingRows(data), [data]);
  const selectedChain = selected?.model_role == null
    ? []
    : resolveModelChain(selected.model_role, data.model_roles);
  const selectedPrimary = selectedChain[0];

  return (
    <Panel title={selected === null ? "Model routing" : `${selected.label} details`} className="graph-routing">
      <div className="graph-routing__body">
        {selected !== null ? (
          <div className="graph-details">
            <dl className="facts">
              <dt>kind</dt>
              <dd>{selected.kind}</dd>
              <dt>mission</dt>
              <dd>{selected.mission}</dd>
              <dt>pod</dt>
              <dd className="mono">{selected.pod ?? "—"}</dd>
              <dt>model_role</dt>
              <dd className="mono">{selected.model_role ?? "—"}</dd>
              <dt>model</dt>
              <dd className="mono">
                {selectedPrimary?.spec.model ?? "—"} {selectedPrimary?.spec.local_only === true && <LocalBadge />}
              </dd>
              <dt>provider</dt>
              <dd className="mono">{selectedPrimary?.spec.provider ?? "—"}</dd>
            </dl>
            <div>
              <h3 className="graph-section-title">Fallback chain</h3>
              {selectedChain.length > 1 ? (
                <FallbackRoles chain={selectedChain.slice(1)} />
              ) : (
                <p className="muted small-note">No fallback roles.</p>
              )}
            </div>
          </div>
        ) : (
          <div className="graph-routes">
            {rows.map(({ node, chain, primary }) => (
              <article key={node.id} className="graph-route">
                <div className="graph-route__node mono">{node.label}</div>
                <div className="graph-route__chain mono">
                  <span>{primary.name}</span>
                  <span className="graph-route__arrow" aria-hidden="true">→</span>
                  <span>{primary.spec.model}</span>
                  <span className="muted">({primary.spec.provider})</span>
                  {primary.spec.local_only && <LocalBadge />}
                </div>
                {chain.length > 1 && <FallbackRoles chain={chain.slice(1)} />}
              </article>
            ))}
          </div>
        )}
      </div>
    </Panel>
  );
}

/* ------------------------------------------------------------------ */
/* Model routing health - circuit breaker state for the fallback ladder */
/* ------------------------------------------------------------------ */

/**
 * The fallback-ladder roles shown in the health panel, in routing priority.
 * Mirrors the free/OpenRouter ladder in config/models.yaml plus the local
 * supervisor and ornith roles. Roles absent from `data.model_roles` render
 * as unknown ("—") until the backend exposes them.
 */
type HealthRole =
  | "supervisor"
  | "ornith"
  | "nemotron"
  | "nemotron-ultra"
  | "gemma4"
  | "flint"
  | "intellect"
  | "nemotron-reasoning"
  | "toolcall-free"
  | "deepseek";

const HEALTH_LADDER: HealthRole[] = [
  "supervisor",
  "ornith",
  "nemotron",
  "nemotron-ultra",
  "gemma4",
  "flint",
  "intellect",
  "nemotron-reasoning",
  "toolcall-free",
  "deepseek",
];

interface FailureEvent {
  model: string;
  latencyMs: number;
  reason: string;
  at: string;
}

interface CircuitSnapshot {
  state: "closed" | "half-open" | "open";
  failures: number;
  calls: number;
  spendUsd: number | null;
  lastFailures: FailureEvent[];
  cooldownRemainingS: number;
}

const EMPTY_CIRCUIT: CircuitSnapshot = {
  state: "closed",
  failures: 0,
  calls: 0,
  spendUsd: null,
  lastFailures: [],
  cooldownRemainingS: 0,
};

function circuitStateRank(state: CircuitSnapshot["state"]): number {
  switch (state) {
    case "open":
      return 2;
    case "half-open":
      return 1;
    default:
      return 0;
  }
}

/**
 * Map a fallback-ladder role to its aggregated circuit-breaker snapshot.
 *
 * An endpoint matches a role when `endpoint.model` equals the role (exact,
 * checked first) or starts with it (prefix, e.g. role `nemotron` matches
 * `nemotron-3.5-lightning`). Each endpoint is claimed by at most one role:
 * exact claims run before prefix claims in ladder order, so a more specific
 * role (e.g. `nemotron-reasoning`) is never swallowed by a shorter role's
 * prefix match (`nemotron`) and nothing is double-counted.
 */
function circuitForRole(role: HealthRole, health: GraphHealthResponse | null): CircuitSnapshot {
  if (health === null) return EMPTY_CIRCUIT;

  const endpoints = health.endpoints;
  const used = new Set<string>();
  const matched = new Map<HealthRole, CircuitEndpointHealth[]>();

  for (const ladderRole of HEALTH_LADDER) {
    const exact = endpoints.filter((ep) => !used.has(ep.key) && ep.model === ladderRole);
    if (exact.length > 0) {
      exact.forEach((ep) => used.add(ep.key));
      matched.set(ladderRole, exact);
    }
  }

  for (const ladderRole of HEALTH_LADDER) {
    if (matched.has(ladderRole)) continue;
    const prefixed = endpoints.filter((ep) => !used.has(ep.key) && ep.model.startsWith(ladderRole));
    if (prefixed.length > 0) {
      prefixed.forEach((ep) => used.add(ep.key));
      matched.set(ladderRole, prefixed);
    }
  }

  const eps = matched.get(role) ?? [];
  if (eps.length === 0) return EMPTY_CIRCUIT;

  const state = eps.reduce<CircuitSnapshot["state"]>(
    (worst, ep) => (circuitStateRank(ep.state) > circuitStateRank(worst) ? ep.state : worst),
    "closed",
  );
  const failures = eps.reduce((sum, ep) => sum + ep.failures, 0);
  const calls = eps.reduce((sum, ep) => sum + ep.calls, 0);

  const spendValues = eps
    .map((ep) => health.model_cost_usd[ep.model])
    .filter((value): value is number => value !== undefined);
  const spendUsd = spendValues.length === 0 ? null : spendValues.reduce((sum, value) => sum + value, 0);

  const lastFailures = eps
    .flatMap((ep) =>
      ep.last_failures.map((failure) => ({
        model: failure.model,
        latencyMs: failure.latency_ms,
        reason: failure.reason,
        at: failure.at,
      })),
    )
    .sort((a, b) => (b.at < a.at ? -1 : b.at > a.at ? 1 : 0))
    .slice(0, 3);

  const cooldownRemainingS = state !== "closed" ? Math.max(0, ...eps.map((ep) => ep.cooldown_remaining_s)) : 0;

  return { state, failures, calls, spendUsd, lastFailures, cooldownRemainingS };
}

function ModelRoutingHealth({
  data,
  health,
}: {
  data: GraphResponse;
  health: ResourceState<GraphHealthResponse>;
}) {
  const [selectedRole, setSelectedRole] = useState<HealthRole | null>(null);

  const snapshots = useMemo(
    () =>
      HEALTH_LADDER.map((role) => ({
        role,
        spec: data.model_roles[role],
        circuit: circuitForRole(role, health.data ?? null),
      })),
    [data, health.data],
  );

  const selected = snapshots.find((snap) => snap.role === selectedRole);
  const unavailable = health.error !== null || (health.data === null && !health.loading);

  return (
    <Panel
      title="Model routing health"
      meta={<span className="mono">circuit breaker · fallback ladder</span>}
      className="graph-health"
    >
      <div className="graph-health__body">
        {unavailable && (
          <p className="graph-health__note">
            Circuit state unavailable — GET /graph/health is not reachable.
          </p>
        )}
        <div className="graph-health__ladder" role="list" aria-label="Model routing health ladder">
          {snapshots.map((snap) => {
            const active = selectedRole === snap.role;
            return (
              <button
                key={snap.role}
                className={["graph-health__rung", active ? "graph-health__rung--active" : ""].join(" ")}
                onClick={() => setSelectedRole(active ? null : snap.role)}
                aria-pressed={active}
              >
                <span
                  className={["graph-health__dot", `graph-health__dot--${snap.circuit.state}`].join(" ")}
                  aria-hidden="true"
                />
                <span className="graph-health__role mono" title={snap.role}>
                  {snap.role}
                </span>
                <span className="graph-health__model mono">{snap.spec?.model ?? "—"}</span>
                <span className="graph-health__failures">
                  {snap.circuit.failures} / {snap.circuit.calls}
                </span>
                <span className="graph-health__spend">
                  {snap.circuit.spendUsd === null ? "—" : `$${snap.circuit.spendUsd.toFixed(4)}`}
                </span>
              </button>
            );
          })}
        </div>
        {selected !== undefined && (
          <div className="graph-health__detail">
            <h3 className="graph-section-title">Last failures — {selected.role}</h3>
            {selected.circuit.state !== "closed" && selected.circuit.cooldownRemainingS > 0 && (
              <p className="muted small-note">
                Cooldown: {selected.circuit.cooldownRemainingS}s remaining
              </p>
            )}
            {selected.circuit.lastFailures.length === 0 ? (
              <p className="muted small-note">No recorded failures.</p>
            ) : (
              <ul className="graph-health__failures">
                {selected.circuit.lastFailures.map((ev, index) => (
                  <li key={index} className="graph-health__failure">
                    <span className="mono">{ev.model}</span>
                    <span className="muted">{ev.latencyMs}ms</span>
                    <span>{ev.reason}</span>
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </div>
    </Panel>
  );
}

function PipelineGraph({ pipe, byId }: { pipe: PipelineDef; byId: Map<string, GraphNode> }) {
  const retryNode = pipe.retryNode ? pipe.roles.find((role) => role.id === pipe.retryNode) : undefined;
  const retryTarget = pipe.roles.find((role) => role.id === (pipe.retryTarget ?? "architect"));

  return (
    <svg className="graph-pipeline__svg" viewBox="0 0 280 190" overflow="visible">
      <defs>
        <marker id="pipe-arrow" markerWidth="7" markerHeight="7" refX="6" refY="3.5" orient="auto">
          <path d="M0,0 L7,3.5 L0,7 Z" fill="var(--accent)" />
        </marker>
      </defs>
      {(pipe.edges ?? []).map(([src, tgt]) => {
        const s = pipe.roles.find((role) => role.id === src);
        const t = pipe.roles.find((role) => role.id === tgt);
        if (!s || !t) return null;
        return (
          <line
            key={`${src}->${tgt}`}
            className="graph-pipeline-edge"
            x1={s.x}
            y1={s.y}
            x2={t.x}
            y2={t.y}
            marker-end="url(#pipe-arrow)"
          />
        );
      })}
      {retryNode && retryTarget && (
        <path
          className="graph-pipeline-edge graph-pipeline-edge--retry"
          d={`M${retryNode.x},${retryNode.y} Q${(retryNode.x + retryTarget.x) / 2},0 ${retryTarget.x},${retryTarget.y}`}
          fill="none"
          marker-end="url(#pipe-arrow)"
        />
      )}
      {pipe.roles.map((role) => {
        const graphNode = byId.get(role.id);
        return (
          <g
            key={role.id}
            className={`graph-pipeline-node${role.id === pipe.retryNode ? " graph-pipeline-node--retry" : ""}`}
            transform={`translate(${role.x},${role.y})`}
          >
            <title>{graphNode?.mission ?? role.role}</title>
            <circle className="graph-pipeline-node__circle" r={5} />
            {role.id === pipe.retryNode && (
              <text className="graph-pipeline-retry" x={12} y={-6}>
                ↻
              </text>
            )}
            <text className="graph-pipeline-node__label" x={10} y={4}>
              {role.label}
            </text>
          </g>
        );
      })}
    </svg>
  );
}

function PipelinePanel({ data }: { data: GraphResponse }) {
  const byId = new Map(data.nodes.map((node) => [node.id, node]));
  const pods = data.nodes.filter((node) => node.kind === "pod" && node.pipeline !== null);
  const pipelineById = new Map(PIPELINES.map((pipe) => [pipe.id, pipe]));

  return (
    <Panel title="Pipelines" className="graph-pipelines">
      <div className="graph-pipelines__body">
        {pods.map((pod) => {
          const pipe = pipelineById.get(pod.pipeline!);
          if (!pipe) return null;
          const roles = pipe.roles.filter((role) => byId.has(role.id));
          if (roles.length === 0) return null;
          return (
            <section key={pod.id} className="graph-pipeline">
              <div className="graph-pipeline__head">
                <h3 className="graph-pipeline__title">{pipe.title}</h3>
              </div>
              {pipe.line ? (
                <div className="graph-pipeline__line">{pipe.line}</div>
              ) : (
                <PipelineGraph pipe={pipe} byId={byId} />
              )}
              <div className="graph-pipeline__roles">
                {roles.map((role) => (
                  <div key={role.id} className="graph-pipeline__role" title={role.role}>
                    <span className="graph-pipeline__role-dot" />
                    {role.label}
                  </div>
                ))}
              </div>
            </section>
          );
        })}
      </div>
    </Panel>
  );
}

function GraphView({
  data,
  health,
  resetVersion,
}: {
  data: GraphResponse;
  health: ResourceState<GraphHealthResponse>;
  resetVersion: number;
}) {
  const layout = useMemo(() => createLayout(data), [data]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const selected = data.nodes.find((node) => node.id === selectedId) ?? null;

  return (
    <div className="graph-layout">
      <Panel
        title="Topology"
        meta={<span className="mono">{data.nodes.length} nodes · {data.edges.length} edges</span>}
        className="graph-topology"
      >
        <GraphCanvas
          layout={layout}
          selectedId={selectedId}
          onSelect={setSelectedId}
          resetVersion={resetVersion}
          modelRoles={data.model_roles}
          visitCounts={new Map<string, number>()}
          tracePath={[]}
        />
        <div className="graph-legend" aria-label="Graph legend">
          {LEGEND_KINDS.map((kind) => (
            <span key={kind} className="graph-legend__item">
              <span className={`graph-legend__dot graph-legend__dot--${kind}`} />
              {kind}
            </span>
          ))}
          <span className="graph-legend__item"><span className="graph-legend__line" />route</span>
          <span className="graph-legend__item"><span className="graph-legend__line graph-legend__line--member" />member</span>
        </div>
      </Panel>
      <div className="graph-sidebar">
        <ModelRoutingPanel data={data} selected={selected} />
        <ModelRoutingHealth data={data} health={health} />
        <PipelinePanel data={data} />
      </div>
    </div>
  );
}

function GraphSkeleton() {
  return (
    <div className="graph-skeleton" aria-hidden="true">
      <span className="skeleton skeleton--tall" />
      <span className="skeleton graph-skeleton__chain" />
    </div>
  );
}

function TraceTimeline({ turns }: { turns: TraceTurn[] }) {
  const [expandedTurn, setExpandedTurn] = useState<number | null>(null);

  const toggle = (turnNumber: number) => {
    setExpandedTurn((prev) => (prev === turnNumber ? null : turnNumber));
  };

  return (
    <Panel title="Turn timeline" meta={<span className="mono">{turns.length} turns</span>} className="graph-timeline">
      <div className="graph-timeline__rows">
        {turns.map((turn) => {
          const role = turn.role ?? "";
          const isRoute = role === "supervisor" || role.endsWith("_supervisor");
          const tools = turn.tool_calls.map((call) => call.tool).join(", ");
          const isExpanded = expandedTurn === turn.turn;
          const prettyToolCalls = turn.tool_calls.length > 0 ? JSON.stringify(turn.tool_calls, null, 2) : null;
          return (
            <article
              key={turn.turn}
              className={`graph-timeline__row${isRoute ? " graph-timeline__row--route" : ""}${isExpanded ? " graph-timeline__row--expanded" : ""}`}
              onClick={() => toggle(turn.turn)}
            >
              <div className="graph-timeline__turn mono">#{turn.turn}</div>
              <div className="graph-timeline__role mono" title={role}>
                {role || "—"}
              </div>
              <div className="graph-timeline__model mono">{turn.model ?? "—"}</div>
              <div className="graph-timeline__latency mono">
                {turn.latency_ms === null ? "—" : `${turn.latency_ms}ms`}
              </div>
              <div className="graph-timeline__tools">
                {tools || "—"}
                <button
                  className="graph-timeline__toggle"
                  aria-expanded={isExpanded}
                  aria-label={isExpanded ? `Collapse turn ${turn.turn} details` : `Expand turn ${turn.turn} details`}
                  onClick={(event) => {
                    event.stopPropagation();
                    toggle(turn.turn);
                  }}
                >
                  {isExpanded ? "▾" : "▸"}
                </button>
              </div>
              <div className="graph-timeline__completion" title={turn.completion ?? ""}>
                {turn.completion ?? "—"}
              </div>
              {isExpanded && (
                <div className="graph-timeline__detail">
                  <div className="graph-timeline__detail__meta">
                    {turn.role && (
                      <span>
                        <span className="graph-timeline__detail__key">role</span>{turn.role}
                      </span>
                    )}
                    {turn.model && (
                      <span>
                        <span className="graph-timeline__detail__key">model</span>{turn.model}
                      </span>
                    )}
                    {turn.provider && (
                      <span>
                        <span className="graph-timeline__detail__key">provider</span>{turn.provider}
                      </span>
                    )}
                    {turn.latency_ms !== null && (
                      <span>
                        <span className="graph-timeline__detail__key">latency</span>{turn.latency_ms}ms
                      </span>
                    )}
                    {turn.created_at && (
                      <span>
                        <span className="graph-timeline__detail__key">created</span>{turn.created_at}
                      </span>
                    )}
                  </div>
                  {turn.completion != null && turn.completion !== "" ? (
                    <>
                      <h3 className="graph-timeline__detail__label">Completion</h3>
                      <div className="graph-timeline__raw" data-testid="trace-completion-detail">
                        {turn.completion}
                      </div>
                    </>
                  ) : null}
                  {prettyToolCalls ? (
                    <>
                      <h3 className="graph-timeline__detail__label">Tool calls</h3>
                      <pre className="mono graph-timeline__raw" data-testid="trace-tool-calls-detail">
                        {prettyToolCalls}
                      </pre>
                    </>
                  ) : null}
                </div>
              )}
            </article>
          );
        })}
      </div>
    </Panel>
  );
}

interface TraceViewProps {
  data: GraphResponse;
  jobs: ResourceState<JobsResponse>;
  trace: ResourceState<JobTraceResponse>;
  selectedJobId: string | null;
  setSelectedJobId: (id: string | null) => void;
  resetVersion: number;
  visitCounts: Map<string, number>;
  tracePath: readonly [string, string][];
}

function TraceView({
  data,
  jobs,
  trace,
  selectedJobId,
  setSelectedJobId,
  resetVersion,
  visitCounts,
  tracePath,
}: TraceViewProps) {
  const layout = useMemo(() => createLayout(data), [data]);
  const turns = trace.data?.turns ?? [];

  return (
    <>
      <div className="graph-trace-toolbar">
        <label className="field__label">Job</label>
        <select
          className="input select"
          value={selectedJobId ?? ""}
          onChange={(event) => setSelectedJobId(event.target.value || null)}
          aria-label="Select a job to trace"
        >
          <option value="">Select a job…</option>
          {jobs.data?.jobs.map((job) => (
            <option key={job.id} value={job.id}>
              {job.id} · {job.status} · {job.agent}
            </option>
          ))}
        </select>
      </div>
      {selectedJobId === null ? (
        <div className="graph-trace-picker">
          <p className="graph-trace-hint">
            Pick a recent job to see how the supervisor dispatched work — the ordered model turns overlaid on the
            topology, plus a turn-by-turn timeline.
          </p>
        </div>
      ) : trace.loading ? (
        <GraphSkeleton />
      ) : trace.error !== null ? (
        <ErrorPanel message={trace.error} onRetry={trace.reload} />
      ) : turns.length === 0 ? (
        <EmptyState
          title="No turns recorded for this job"
          hint="Sync runs aren't traced. Background jobs record each model turn."
          action={<Button variant="ghost" onClick={trace.reload}>Retry</Button>}
        />
      ) : (
        <div className="graph-layout">
          <Panel
            title="Trace"
            meta={<span className="mono">{trace.data?.job.id} · {turns.length} turns</span>}
            className="graph-topology"
          >
            <GraphCanvas
              layout={layout}
              selectedId={null}
              onSelect={() => {}}
              resetVersion={resetVersion}
              modelRoles={data.model_roles}
              visitCounts={visitCounts}
              tracePath={tracePath}
            />
            <div className="graph-legend" aria-label="Graph legend">
              {LEGEND_KINDS.map((kind) => (
                <span key={kind} className="graph-legend__item">
                  <span className={`graph-legend__dot graph-legend__dot--${kind}`} />
                  {kind}
                </span>
              ))}
              <span className="graph-legend__item"><span className="graph-legend__line" />route</span>
              <span className="graph-legend__item"><span className="graph-legend__line graph-legend__line--member" />member</span>
              <span className="graph-legend__item"><span className="graph-legend__line graph-trace-path" />trace path</span>
            </div>
          </Panel>
          <TraceTimeline turns={turns} />
        </div>
      )}
    </>
  );
}

export function GraphPage() {
  const { token, openModal } = useAuth();
  const connected = token !== null;
  const graph = useResource((signal) => api.graph(signal), [connected], { enabled: connected });
  const health = useResource((signal) => api.graphHealth(signal), [], { pollMs: 10000 });
  const jobs = useResource((signal) => api.listJobs({ limit: 20 }, signal), [connected], { enabled: connected });
  const [resetVersion, setResetVersion] = useState(0);
  const [mode, setMode] = useState<"topology" | "trace">("topology");
  const [selectedJobId, setSelectedJobId] = useState<string | null>(null);
  const trace = useResource(
    (signal) => api.jobTrace(selectedJobId!, signal),
    [connected, selectedJobId],
    { enabled: connected && selectedJobId !== null },
  );

  const turns = trace.data?.turns ?? [];
  const [visitCounts, tracePath] = useMemo(() => {
    const counts = new Map<string, number>();
    const pairs: [string, string][] = [];
    for (const turn of turns) {
      const role = turn.role;
      if (role !== null) {
        counts.set(role, (counts.get(role) ?? 0) + 1);
      }
    }
    for (let i = 0; i + 1 < turns.length; i += 1) {
      const from = turns[i]?.role;
      const to = turns[i + 1]?.role;
      if (from === null || from === undefined || to === null || to === undefined) continue;
      pairs.push([from, to]);
    }
    return [counts, pairs];
  }, [turns]);

  return (
    <>
      <PageHeader
        title="Graph"
        subtitle="GET /graph"
        actions={
          <>
            <Button
              variant="ghost"
              onClick={() => setResetVersion((version) => version + 1)}
              disabled={!connected || graph.data === null}
            >
              <RotateCcw size={12} aria-hidden="true" />
              Reset
            </Button>
            <Segmented
              options={[
                { value: "topology", label: "Topology" },
                { value: "trace", label: "Trace" },
              ]}
              value={mode}
              onChange={setMode}
              ariaLabel="Graph view"
            />
          </>
        }
      />
      <div className="page">
        {!connected ? (
          <EmptyState
            title="Not connected"
            hint="Connect with your staffd API token to inspect the agent topology."
            action={<Button variant="primary" onClick={openModal}>Connect</Button>}
          />
        ) : graph.data === null ? (
          graph.error !== null ? (
            <ErrorPanel message={graph.error} onRetry={graph.reload} />
          ) : (
            <GraphSkeleton />
          )
        ) : graph.data.nodes.length === 0 ? (
          <EmptyState
            title="No graph nodes"
            hint="The staffd graph endpoint returned an empty topology."
            action={<Button variant="ghost" onClick={graph.reload}>Retry</Button>}
          />
        ) : mode === "topology" ? (
          <GraphView data={graph.data} health={health} resetVersion={resetVersion} />
        ) : (
          <TraceView
            data={graph.data}
            jobs={jobs}
            trace={trace}
            selectedJobId={selectedJobId}
            setSelectedJobId={setSelectedJobId}
            resetVersion={resetVersion}
            visitCounts={visitCounts}
            tracePath={tracePath}
          />
        )}
      </div>
    </>
  );
}
