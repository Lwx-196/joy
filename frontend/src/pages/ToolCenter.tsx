import { useEffect, useMemo, useState, type DragEvent as ReactDragEvent, type PointerEvent as ReactPointerEvent } from "react";
import { useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import {
  analyzeCaseImagesVision,
  attachVideoRunOutput,
  cancelToolRun,
  cancelVideoRun,
  createToolRun,
  createVideoRun,
  deleteToolRun,
  deleteVideoRun,
  fetchAllToolPresets,
  fetchToolCatalog,
  fetchToolRun,
  fetchToolRuns,
  fetchToolUpstreamModels,
  fetchVideoCatalog,
  fetchVideoRuns,
  retryToolRun,
  syncVideoRun,
  toolRunFileUrl,
  triggerVideoFlowEdit,
  updateVideoWebHandoff,
  videoRunFileUrl,
  type FacialSubregionItem,
  type FocusRegion,
  type ManualRenderImageInput,
  type ToolCatalogItem,
  type ToolReferenceImageInput,
  type ToolRunCreatePayload,
  type ToolRunRecord,
  type VideoMotionPreset,
  type VideoReferenceAssetInput,
  type VideoRunCreatePayload,
  type VideoRunRecord,
  type VideoToolCatalogItem,
  type VisionAnalyzeResponse,
} from "../api";
import { Ico } from "../components/atoms";
import { BeforeAfterCompare } from "../components/BeforeAfterCompare";
import { LANLANLI_MODULE_BY_KEY, LANLANLI_MODULES } from "../lib/lanlanli-modules";

const ACCEPT = "image/jpeg,image/png,image/webp,image/heic,image/heif,.jpg,.jpeg,.png,.webp,.heic,.heif";
const VIDEO_ACCEPT = "video/mp4,video/quicktime,video/webm,.mp4,.mov,.webm";

const REFINE_TOOL_ORDER = ["single-area-adjustment", "ai-retouch", "healvision"];
const CREATIVE_TOOL_ORDER = ["prevsim", "second-life", "free-image", "ai-model"];
const VIDEO_TOOL_KEYS = new Set(["text-image-to-video", "motion-mimic", "micro-motion"]);
const STEP1_CLINICAL_TOOLS = new Set(["single-area-adjustment", "prevsim", "ai-retouch", "healvision"]);
const HANDOFF_KIND_PRIORITY = [
  "prevsim_after_raw",
  "generated_raw",
  "prevsim_after",
  "ai_after_simulation",
] as const;

interface HandoffLineageInfo {
  source_run_id: number;
  source_tool?: string;
  source_kind?: string;
  source_targets?: string[];
  mode?: string;
}

function pickHandoffOutputKind(run: ToolRunRecord): string | null {
  if (run.status !== "done" && run.status !== "done_with_issues") return null;
  const available = new Set(run.output_refs.map((r) => r.kind));
  for (const kind of HANDOFF_KIND_PRIORITY) {
    if (available.has(kind)) return kind;
  }
  return null;
}

function readHandoffLineage(audit: Record<string, unknown> | undefined): HandoffLineageInfo | null {
  const raw = audit?.handoff_lineage;
  if (!raw || typeof raw !== "object") return null;
  const obj = raw as Record<string, unknown>;
  if (typeof obj.source_run_id !== "number" || !Number.isFinite(obj.source_run_id)) return null;
  return {
    source_run_id: obj.source_run_id,
    source_tool: typeof obj.source_tool === "string" ? obj.source_tool : undefined,
    source_kind: typeof obj.source_kind === "string" ? obj.source_kind : undefined,
    source_targets: Array.isArray(obj.source_targets)
      ? obj.source_targets.filter((x): x is string => typeof x === "string" && x.trim().length > 0)
      : [],
    mode: typeof obj.mode === "string" ? obj.mode : undefined,
  };
}

function formatTargetsSuffix(targets?: string[]): string {
  const cleaned = (targets ?? []).map((s) => s.trim()).filter(Boolean);
  return cleaned.length > 0 ? ` · ${cleaned.join("、")}` : "";
}

interface UploadedImage {
  name: string;
  dataUrl: string;
}

interface UploadedRefImage extends UploadedImage {
  id: string;
  role: string;
  sourceType?: "upload" | "tool_run";
  sourceRunId?: number;
  sourceOutputKind?: string;
  sourceTool?: string;
  sourceTargets?: string[];
}

interface DrawingBox {
  startX: number;
  startY: number;
  region: FocusRegion;
}

const clamp01 = (v: number) => Math.max(0, Math.min(1, v));

const regionFromPoints = (x1: number, y1: number, x2: number, y2: number): FocusRegion => {
  const left = Math.min(x1, x2);
  const top = Math.min(y1, y2);
  const right = Math.max(x1, x2);
  const bottom = Math.max(y1, y2);
  return {
    x: Number(left.toFixed(4)),
    y: Number(top.toFixed(4)),
    width: Number(Math.max(0, right - left).toFixed(4)),
    height: Number(Math.max(0, bottom - top).toFixed(4)),
  };
};

function readFileAsDataUrl(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ""));
    reader.onerror = () => reject(new Error("failed to read file"));
    reader.readAsDataURL(file);
  });
}

function extractApiError(err: unknown, fallback: string): string {
  if (err && typeof err === "object") {
    const maybeResp = (err as { response?: { data?: { detail?: unknown } } }).response;
    const detail = maybeResp?.data?.detail;
    if (typeof detail === "string" && detail.trim()) return detail;
    if (err instanceof Error && err.message) return err.message;
  }
  return fallback;
}

function asNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function formatPct(value: number | null): string {
  if (value === null) return "—";
  return `${(value * 100).toFixed(1)}%`;
}

function formatNum(value: number | null): string {
  if (value === null) return "—";
  return value.toFixed(2);
}

function statusBadgeStyle(status: string): { bg: string; color: string; border: string; dot: string } {
  if (status === "done") return { bg: "var(--ok-50)", color: "var(--ok)", border: "var(--ok-100)", dot: "var(--ok)" };
  if (status === "done_with_issues") return { bg: "var(--amber-50)", color: "var(--amber-ink)", border: "var(--amber-200)", dot: "var(--amber)" };
  if (status === "failed" || status === "cancelled") return { bg: "var(--err-50)", color: "var(--err)", border: "var(--err-100)", dot: "var(--err)" };
  if (status === "running" || status === "queued" || status === "awaiting_upload") {
    return { bg: "var(--cyan-50)", color: "var(--cyan-ink)", border: "var(--cyan-200)", dot: "var(--cyan)" };
  }
  return { bg: "var(--bg-2)", color: "var(--ink-3)", border: "var(--line)", dot: "var(--ink-4)" };
}

function isActiveStatus(status: string | null | undefined): boolean {
  return status === "queued" || status === "running";
}

type VideoProviderKey =
  | "google_flow_auto"
  | "google_flow_web"
  | "google_ai_studio_web"
  | "direct_tuzi_videos";

function isWebHandoffProvider(provider: string | null | undefined): boolean {
  return (
    provider === "google_flow_auto" ||
    provider === "google_flow_web" ||
    provider === "google_ai_studio_web"
  );
}

function isFlowProvider(provider: string | null | undefined): boolean {
  return provider === "google_flow_auto" || provider === "google_flow_web";
}

function pickFilmstripThumb(run: ToolRunRecord): string | null {
  const priority = [
    "ai_after_simulation",
    "prevsim_after",
    "prevsim_during",
    "prevsim_before",
    "original_after",
    "before_reference",
  ];
  const byKind = new Map(run.output_refs.map((r) => [r.kind, r]));
  for (const kind of priority) {
    const ref = byKind.get(kind);
    if (ref) return ref.url || toolRunFileUrl(run.id, kind);
  }
  return null;
}

export default function ToolCenter() {
  const { t } = useTranslation("toolCenter");
  const qc = useQueryClient();

  const catalogQuery = useQuery({
    queryKey: ["tool-runs", "catalog"],
    queryFn: fetchToolCatalog,
  });

  const presetsQuery = useQuery({
    queryKey: ["tool-runs", "presets"],
    queryFn: fetchAllToolPresets,
  });

  const historyQuery = useQuery({
    queryKey: ["tool-runs", "list"],
    queryFn: () => fetchToolRuns(30),
    refetchInterval: (query) => {
      const list = query.state.data ?? [];
      return list.some((r) => isActiveStatus(r.status)) ? 1500 : false;
    },
  });

  const videoCatalogQuery = useQuery({
    queryKey: ["video-runs", "catalog"],
    queryFn: fetchVideoCatalog,
  });

  const videoHistoryQuery = useQuery({
    queryKey: ["video-runs", "list"],
    queryFn: () => fetchVideoRuns(20),
    refetchInterval: (query) => {
      const list = query.state.data ?? [];
      return list.some((r) => isActiveStatus(r.status)) ? 3000 : false;
    },
  });

  const tools = useMemo(() => catalogQuery.data?.tools ?? [], [catalogQuery.data]);
  const videoTools = useMemo(() => videoCatalogQuery.data?.tools ?? [], [videoCatalogQuery.data]);
  const [searchParams, setSearchParams] = useSearchParams();
  const [localToolKey, setLocalToolKey] = useState<string>("single-area-adjustment");
  const selectedToolKey = searchParams.get("tool") || localToolKey;
  const isVideoTool = VIDEO_TOOL_KEYS.has(selectedToolKey);
  const activeVideoTool: VideoToolCatalogItem | undefined = useMemo(
    () => videoTools.find((item) => item.key === selectedToolKey),
    [videoTools, selectedToolKey]
  );
  const activeTool: ToolCatalogItem | undefined = useMemo(
    () => (isVideoTool ? undefined : tools.find((item) => item.key === selectedToolKey) ?? tools[0]),
    [isVideoTool, tools, selectedToolKey]
  );
  const effectiveToolKey = isVideoTool ? selectedToolKey : (activeTool?.key ?? selectedToolKey);
  const activeVisual = LANLANLI_MODULE_BY_KEY[effectiveToolKey] ?? LANLANLI_MODULES[0];

  const groupedTools = useMemo(() => {
    const byKey = new Map(tools.map((tool) => [tool.key, tool]));
    const refine = REFINE_TOOL_ORDER.map((k) => byKey.get(k)).filter(Boolean) as ToolCatalogItem[];
    const creative = CREATIVE_TOOL_ORDER.map((k) => byKey.get(k)).filter(Boolean) as ToolCatalogItem[];
    const known = new Set([...REFINE_TOOL_ORDER, ...CREATIVE_TOOL_ORDER]);
    const extra = tools.filter((tool) => !known.has(tool.key));
    return { refine, creative: [...creative, ...extra] };
  }, [tools]);

  // Center stage view mode: edit canvas vs inspect result
  const [stageMode, setStageMode] = useState<"canvas" | "result">("canvas");

  // Uploaded images
  const [mainImage, setMainImage] = useState<UploadedImage | null>(null);
  const [beforeImage, setBeforeImage] = useState<UploadedImage | null>(null);
  const [maskImage, setMaskImage] = useState<UploadedImage | null>(null);
  const [refImages, setRefImages] = useState<UploadedRefImage[]>([]);
  const [isDragOver, setIsDragOver] = useState(false);

  // Box drawing
  const [focusRegions, setFocusRegions] = useState<FocusRegion[]>([]);
  const [drawingBox, setDrawingBox] = useState<DrawingBox | null>(null);

  // Single-area & fine sub-region state
  const [partSearch, setPartSearch] = useState("");
  const [activeZone, setActiveZone] = useState<string>("all");
  const [selectedParts, setSelectedParts] = useState<Record<string, string>>({});
  const [viewAngle, setViewAngle] = useState("front");
  const [strength, setStrength] = useState("light");
  const [simulationTrack, setSimulationTrack] = useState<"auto" | "postop_refine" | "preop_simulation">("auto");

  // Vision diagnosis state
  const [visionResult, setVisionResult] = useState<VisionAnalyzeResponse | null>(null);
  const [visionError, setVisionError] = useState<string | null>(null);
  const [aiRecommendedKeys, setAiRecommendedKeys] = useState<Record<string, string>>({});

  // Stickers state
  const [selectedStickers, setSelectedStickers] = useState<string[]>([]);
  const [activeStickerCat, setActiveStickerCat] = useState("face");

  // Second-life state
  const [sceneKey, setSceneKey] = useState("");
  const [outfitKey, setOutfitKey] = useState("");
  const [hairstyleKey, setHairstyleKey] = useState("");
  const [poseKey, setPoseKey] = useState("");
  const [styleMode, setStyleMode] = useState("");
  const [angleText, setAngleText] = useState("");
  const [shotText, setShotText] = useState("");
  const [bystanders, setBystanders] = useState("");

  // Free-image state
  const [freePrompt, setFreePrompt] = useState("");
  const [realSkinMode, setRealSkinMode] = useState(true);

  // PreVSim state
  const [prevsimProject, setPrevsimProject] = useState("");
  const [prevsimImprovement, setPrevsimImprovement] = useState("mild");
  const [prevsimStages, setPrevsimStages] = useState<string[]>(["before", "during", "after"]);
  const [prevsimLockFace, setPrevsimLockFace] = useState(true);
  const [beforePrompt, setBeforePrompt] = useState("");
  const [duringPrompt, setDuringPrompt] = useState("");
  const [afterPrompt, setAfterPrompt] = useState("");

  // AI Model Canvas state (7 image node modes)
  const [aiModelMode, setAiModelMode] = useState("generate_model");
  const [aiModelParams, setAiModelParams] = useState<Record<string, string>>({
    gender: "女",
    age: "25-30岁",
    body_type: "匀称",
    image_req: "",
    scene_req: "",
    part: "",
    change_level: "自然",
    requirement: "",
    person_a_position: "左侧",
    person_a_gesture: "自然微笑",
    person_b_position: "右侧",
    person_b_gesture: "自然微笑",
    description: "",
    ref_note: "",
  });

  // Isolated Video Lab state (/api/video-runs)
  const [videoProvider, setVideoProvider] = useState<VideoProviderKey>("google_flow_auto");
  const [videoPrompt, setVideoPrompt] = useState("");
  const [videoNegativePrompt, setVideoNegativePrompt] = useState("变形，闪烁，身份漂移，多余肢体，文字，水印");
  const [videoModel, setVideoModel] = useState("");
  const [videoDuration, setVideoDuration] = useState<number>(5);
  const [videoAspectRatio, setVideoAspectRatio] = useState<"9:16" | "16:9" | "1:1">("9:16");
  const [videoResolution, setVideoResolution] = useState<"720p" | "1080p">("720p");
  const [videoMotionPreset, setVideoMotionPreset] = useState<string>("gentle_smile");
  const [motionVideoFile, setMotionVideoFile] = useState<UploadedImage | null>(null);
  const [motionVideoUrl, setMotionVideoUrl] = useState("");
  const [selectedVideoRunId, setSelectedVideoRunId] = useState<number | null>(null);
  const [latestVideoRun, setLatestVideoRun] = useState<VideoRunRecord | null>(null);

  // Shared controls
  const [focusTargetsText, setFocusTargetsText] = useState("");
  const [globalNote, setGlobalNote] = useState("");
  const [promptOverride, setPromptOverride] = useState("");
  const [imageModelsByTool, setImageModelsByTool] = useState<Record<string, string>>({});
  const [customModelByTool, setCustomModelByTool] = useState<Record<string, string>>({});
  const [isRefreshingModels, setIsRefreshingModels] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);

  const upstreamModelsQuery = useQuery({
    queryKey: ["tool-runs", "models"],
    queryFn: () => fetchToolUpstreamModels(false),
    staleTime: 60_000,
  });

  const handleRefreshUpstreamModels = async () => {
    setIsRefreshingModels(true);
    try {
      const fresh = await fetchToolUpstreamModels(true);
      qc.setQueryData(["tool-runs", "models"], fresh);
    } finally {
      setIsRefreshingModels(false);
    }
  };

  // Selected run for result inspection
  const [selectedRunId, setSelectedRunId] = useState<number | null>(null);
  const [latestCreatedRun, setLatestCreatedRun] = useState<ToolRunRecord | null>(null);
  const [deletingRunId, setDeletingRunId] = useState<number | null>(null);
  const [deletingVideoRunId, setDeletingVideoRunId] = useState<number | null>(null);

  const activeRunQuery = useQuery({
    queryKey: ["tool-runs", "detail", selectedRunId],
    queryFn: () => fetchToolRun(selectedRunId as number),
    enabled: selectedRunId !== null,
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      return isActiveStatus(status) ? 1000 : false;
    },
  });

  const inspectedRun: ToolRunRecord | null = useMemo(() => {
    const runs = historyQuery.data ?? [];
    if (selectedRunId !== null) {
      if (activeRunQuery.data && activeRunQuery.data.id === selectedRunId) {
        return activeRunQuery.data;
      }
      const fromList = runs.find((r) => r.id === selectedRunId);
      if (fromList) return fromList;
      if (latestCreatedRun?.id === selectedRunId) return latestCreatedRun;
    }
    return latestCreatedRun ?? runs[0] ?? null;
  }, [historyQuery.data, selectedRunId, latestCreatedRun, activeRunQuery.data]);

  const runMutation = useMutation({
    mutationFn: (payload: ToolRunCreatePayload) => createToolRun(payload),
    onSuccess: (created) => {
      setFormError(null);
      setLatestCreatedRun(created);
      setSelectedRunId(created.id);
      setStageMode("result");
      qc.setQueryData(["tool-runs", "detail", created.id], created);
      void qc.invalidateQueries({ queryKey: ["tool-runs", "list"] });
    },
    onError: (err) => {
      setFormError(extractApiError(err, t("errors.submitFailed")));
    },
  });

  const cancelMutation = useMutation({
    mutationFn: (runId: number) => cancelToolRun(runId),
    onSuccess: (updated) => {
      setFormError(null);
      setLatestCreatedRun(updated);
      qc.setQueryData(["tool-runs", "detail", updated.id], updated);
      void qc.invalidateQueries({ queryKey: ["tool-runs", "list"] });
    },
    onError: (err) => {
      setFormError(extractApiError(err, t("errors.submitFailed")));
    },
  });

  const retryMutation = useMutation({
    mutationFn: (runId: number) => retryToolRun(runId, true),
    onSuccess: (updated) => {
      setFormError(null);
      setLatestCreatedRun(updated);
      setSelectedRunId(updated.id);
      setStageMode("result");
      qc.setQueryData(["tool-runs", "detail", updated.id], updated);
      void qc.invalidateQueries({ queryKey: ["tool-runs", "list"] });
    },
    onError: (err) => {
      setFormError(extractApiError(err, t("errors.submitFailed")));
    },
  });

  const deleteMutation = useMutation({
    mutationFn: (runId: number) => deleteToolRun(runId),
    onMutate: (runId) => {
      setDeletingRunId(runId);
    },
    onSuccess: (_, deletedId) => {
      setFormError(null);
      qc.removeQueries({ queryKey: ["tool-runs", "detail", deletedId], exact: true });
      const currentList = qc.getQueryData<ToolRunRecord[]>(["tool-runs", "list"]) ?? [];
      const remaining = currentList.filter((r) => r.id !== deletedId);
      qc.setQueryData<ToolRunRecord[]>(["tool-runs", "list"], remaining);
      setLatestCreatedRun((prev) => (prev?.id === deletedId ? null : prev));
      if (selectedRunId === deletedId || inspectedRun?.id === deletedId) {
        if (remaining.length > 0) {
          setSelectedRunId(remaining[0].id);
        } else {
          setSelectedRunId(null);
          setStageMode("canvas");
        }
      }
      void qc.invalidateQueries({ queryKey: ["tool-runs", "list"] });
    },
    onError: (err) => {
      setFormError(extractApiError(err, t("errors.deleteFailed")));
    },
    onSettled: () => {
      setDeletingRunId(null);
    },
  });

  const videoRuns = useMemo(() => videoHistoryQuery.data ?? [], [videoHistoryQuery.data]);
  const inspectedVideoRun: VideoRunRecord | null = useMemo(() => {
    if (selectedVideoRunId !== null) {
      const fromList = videoRuns.find((r) => r.id === selectedVideoRunId);
      if (fromList) return fromList;
      if (latestVideoRun?.id === selectedVideoRunId) return latestVideoRun;
    }
    return latestVideoRun ?? videoRuns[0] ?? null;
  }, [videoRuns, selectedVideoRunId, latestVideoRun]);

  const videoRunMutation = useMutation({
    mutationFn: (payload: VideoRunCreatePayload) => createVideoRun(payload),
    onSuccess: (created) => {
      setFormError(null);
      setLatestVideoRun(created);
      setSelectedVideoRunId(created.id);
      setStageMode("result");
      void qc.invalidateQueries({ queryKey: ["video-runs", "list"] });
    },
    onError: (err) => {
      setFormError(extractApiError(err, t("errors.submitFailed")));
    },
  });

  const videoSyncMutation = useMutation({
    mutationFn: (runId: number) => syncVideoRun(runId),
    onSuccess: (updated) => {
      setFormError(null);
      setLatestVideoRun(updated);
      void qc.invalidateQueries({ queryKey: ["video-runs", "list"] });
    },
    onError: (err) => {
      setFormError(extractApiError(err, t("errors.submitFailed")));
    },
  });

  const videoCancelMutation = useMutation({
    mutationFn: (runId: number) => cancelVideoRun(runId),
    onSuccess: (updated) => {
      setFormError(null);
      setLatestVideoRun(updated);
      void qc.invalidateQueries({ queryKey: ["video-runs", "list"] });
    },
    onError: (err) => {
      setFormError(extractApiError(err, t("errors.submitFailed")));
    },
  });

  const videoAttachMutation = useMutation({
    mutationFn: async ({ runId, file }: { runId: number; file: File }) => {
      const dataUrl = await readFileAsDataUrl(file);
      return attachVideoRunOutput(runId, { upload_name: file.name, data_url: dataUrl });
    },
    onSuccess: (updated) => {
      setFormError(null);
      setLatestVideoRun(updated);
      setSelectedVideoRunId(updated.id);
      void qc.invalidateQueries({ queryKey: ["video-runs", "list"] });
    },
    onError: (err) => {
      setFormError(extractApiError(err, t("video.webAttachFailed")));
    },
  });

  const videoSaveUrlMutation = useMutation({
    mutationFn: ({ runId, externalUrl }: { runId: number; externalUrl: string }) =>
      updateVideoWebHandoff(runId, { external_url: externalUrl.trim() || null }),
    onSuccess: (updated) => {
      setFormError(null);
      setLatestVideoRun(updated);
      setSelectedVideoRunId(updated.id);
      void qc.invalidateQueries({ queryKey: ["video-runs", "list"] });
    },
    onError: (err) => {
      setFormError(extractApiError(err, t("video.webSaveUrlFailed")));
    },
  });

  const videoFlowEditMutation = useMutation({
    mutationFn: ({
      runId,
      presetKey,
      instruction,
    }: {
      runId: number;
      presetKey?: string | null;
      instruction?: string | null;
    }) =>
      triggerVideoFlowEdit(runId, {
        preset_key: presetKey || null,
        instruction: instruction || null,
        async_mode: true,
      }),
    onSuccess: (updated) => {
      setFormError(null);
      setLatestVideoRun(updated);
      setSelectedVideoRunId(updated.id);
      setStageMode("result");
      void qc.invalidateQueries({ queryKey: ["video-runs", "list"] });
    },
    onError: (err) => {
      setFormError(extractApiError(err, t("video.autoSecondaryFailed")));
    },
  });

  const videoDeleteMutation = useMutation({
    mutationFn: (runId: number) => deleteVideoRun(runId),
    onMutate: (runId) => {
      setDeletingVideoRunId(runId);
    },
    onSuccess: (_, deletedId) => {
      setFormError(null);
      const currentList = qc.getQueryData<VideoRunRecord[]>(["video-runs", "list"]) ?? [];
      const remaining = currentList.filter((r) => r.id !== deletedId);
      qc.setQueryData<VideoRunRecord[]>(["video-runs", "list"], remaining);
      setLatestVideoRun((prev) => (prev?.id === deletedId ? null : prev));
      if (selectedVideoRunId === deletedId || inspectedVideoRun?.id === deletedId) {
        if (remaining.length > 0) {
          setSelectedVideoRunId(remaining[0].id);
        } else {
          setSelectedVideoRunId(null);
          setStageMode("canvas");
        }
      }
      void qc.invalidateQueries({ queryKey: ["video-runs", "list"] });
    },
    onError: (err) => {
      setFormError(extractApiError(err, t("errors.deleteFailed")));
    },
    onSettled: () => {
      setDeletingVideoRunId(null);
    },
  });

  const visionMutation = useMutation({
    mutationFn: () => {
      const imgs: { filename: string; data_url: string }[] = [];
      if (mainImage) imgs.push({ filename: mainImage.name, data_url: mainImage.dataUrl });
      if (beforeImage) imgs.push({ filename: beforeImage.name, data_url: beforeImage.dataUrl });
      return analyzeCaseImagesVision({
        images: imgs,
        project_hint: globalNote.trim() || focusTargetsText.trim() || null,
        on_low_confidence: "confirm",
        max_subregions: 5,
      });
    },
    onSuccess: (res) => {
      setVisionError(null);
      setVisionResult(res);
      if (res.workflow_track === "postop_refine" || res.workflow_track === "preop_simulation") {
        setSimulationTrack(res.workflow_track);
      }
      const primaryView = res.images[0]?.view;
      if (primaryView && ["front", "three_quarter_left", "three_quarter_right", "left_profile", "right_profile"].includes(primaryView)) {
        setViewAngle(primaryView);
      }
      const nextParts: Record<string, string> = {};
      const nextRec: Record<string, string> = {};
      const nextBoxes: FocusRegion[] = [];
      let topStrength: string | null = null;
      for (const sub of res.recommended_subregions) {
        nextParts[sub.key] = "";
        nextRec[sub.key] = sub.issue_evidence;
        if (!topStrength) topStrength = sub.suggested_strength;
        if (sub.bbox) {
          nextBoxes.push({
            ...sub.bbox,
            label: sub.label,
            instruction: sub.issue_evidence,
          });
        }
      }
      setAiRecommendedKeys(nextRec);
      if (Object.keys(nextParts).length > 0) {
        setSelectedParts(nextParts);
      }
      if (topStrength) {
        setStrength(topStrength);
      }
      if (nextBoxes.length > 0 && activeTool?.supports_regions) {
        setFocusRegions(nextBoxes);
      }
    },
    onError: (err) => {
      setVisionError(extractApiError(err, t("vision.failed")));
    },
  });

  const presets = presetsQuery.data;
  const subregionsTaxonomy = presets?.subregions ?? presets?.single_area.subregions;
  const allSubregions: FacialSubregionItem[] = useMemo(() => {
    if (subregionsTaxonomy?.items?.length) return subregionsTaxonomy.items;
    return (presets?.single_area.parts ?? []).map((p) => ({
      key: p.key,
      parent_zone: "general",
      label: p.label,
      aliases: [],
      hint: p.hint,
      placeholder: p.placeholder,
      boundary_anchor: "",
      forbidden_drift: "",
      postop_refine_action: p.instruction,
      preop_sim_action: p.instruction,
      anti_artifact_guard: "",
    }));
  }, [presets, subregionsTaxonomy]);

  const filteredParts = useMemo(() => {
    const base =
      activeZone === "all"
        ? allSubregions
        : allSubregions.filter((p) => p.parent_zone === activeZone);
    const q = partSearch.trim().toLowerCase();
    if (!q) return base;
    return base.filter(
      (p) =>
        p.label.toLowerCase().includes(q) ||
        p.key.toLowerCase().includes(q) ||
        p.hint.toLowerCase().includes(q) ||
        p.aliases.some((a) => a.toLowerCase().includes(q))
    );
  }, [allSubregions, activeZone, partSearch]);

  const selectedPartKeys = useMemo(() => Object.keys(selectedParts), [selectedParts]);

  const handleUploadSingle = async (
    file: File | null,
    setter: (img: UploadedImage | null) => void,
    clearBoxes = false
  ) => {
    if (!file) return;
    const dataUrl = await readFileAsDataUrl(file);
    setter({ name: file.name, dataUrl });
    if (clearBoxes) setFocusRegions([]);
    setStageMode("canvas");
  };

  const handleAddReference = async (file: File | null) => {
    if (!file) return;
    const maxRefs = activeTool?.max_reference_images ?? 3;
    if (refImages.length >= maxRefs) return;
    const dataUrl = await readFileAsDataUrl(file);
    const defaultRole = effectiveToolKey === "prevsim" ? "identity" : `reference_${refImages.length + 1}`;
    setRefImages((prev) => [
      ...prev,
      { id: `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`, name: file.name, dataUrl, role: defaultRole },
    ]);
    setStageMode("canvas");
  };

  const pointFromPointer = (e: ReactPointerEvent<HTMLElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    return {
      x: clamp01((e.clientX - rect.left) / Math.max(rect.width, 1)),
      y: clamp01((e.clientY - rect.top) / Math.max(rect.height, 1)),
    };
  };

  const startDraw = (e: ReactPointerEvent<HTMLElement>) => {
    if (!mainImage || runMutation.isPending) return;
    e.preventDefault();
    e.currentTarget.setPointerCapture(e.pointerId);
    const pt = pointFromPointer(e);
    setDrawingBox({ startX: pt.x, startY: pt.y, region: regionFromPoints(pt.x, pt.y, pt.x, pt.y) });
  };

  const moveDraw = (e: ReactPointerEvent<HTMLElement>) => {
    if (!drawingBox) return;
    e.preventDefault();
    const pt = pointFromPointer(e);
    setDrawingBox((cur) =>
      cur ? { ...cur, region: regionFromPoints(cur.startX, cur.startY, pt.x, pt.y) } : null
    );
  };

  const finishDraw = (e: ReactPointerEvent<HTMLElement>) => {
    if (!drawingBox) return;
    e.preventDefault();
    const reg = drawingBox.region;
    setDrawingBox(null);
    if (reg.width < 0.03 || reg.height < 0.03) return;
    setFocusRegions((prev) => [
      ...prev,
      {
        ...reg,
        label: selectedPartKeys[prev.length]
          ? presets?.single_area.parts.find((p) => p.key === selectedPartKeys[prev.length])?.label ?? ""
          : "",
        instruction: "",
      },
    ]);
  };

  const togglePart = (key: string) => {
    setSelectedParts((prev) => {
      const next = { ...prev };
      if (key in next) {
        delete next[key];
      } else {
        next[key] = "";
      }
      return next;
    });
  };

  const toggleSticker = (key: string) => {
    setSelectedStickers((prev) =>
      prev.includes(key) ? prev.filter((item) => item !== key) : [...prev, key]
    );
  };

  const togglePrevsimStage = (stage: string) => {
    setPrevsimStages((prev) =>
      prev.includes(stage) ? prev.filter((item) => item !== stage) : [...prev, stage]
    );
  };

  const handleSubmit = () => {
    setFormError(null);

    if (isVideoTool) {
      const refInputs: VideoReferenceAssetInput[] = refImages.map((img) =>
        img.sourceType === "tool_run" && img.sourceRunId
          ? {
              kind: "tool_run",
              source_run_id: img.sourceRunId,
              source_kind: img.sourceOutputKind ?? null,
              upload_name: img.name,
              role: "identity",
            }
          : {
              kind: "upload",
              upload_name: img.name,
              data_url: img.dataUrl,
              role: "identity",
            }
      );
      if (activeVideoTool?.requires_reference_image && refInputs.length === 0) {
        setFormError(t("errors.videoRefRequired"));
        return;
      }
      let motionVideoPayload: VideoReferenceAssetInput | null = null;
      if (motionVideoFile) {
        motionVideoPayload = {
          kind: "upload",
          upload_name: motionVideoFile.name,
          data_url: motionVideoFile.dataUrl,
          role: "motion",
        };
      } else if (motionVideoUrl.trim()) {
        motionVideoPayload = {
          kind: "url",
          url: motionVideoUrl.trim(),
          role: "motion",
        };
      }
      if (activeVideoTool?.requires_motion_video && !motionVideoPayload) {
        setFormError(t("errors.videoMotionRequired"));
        return;
      }
      if (effectiveToolKey === "motion-mimic" && videoProvider === "google_flow_auto") {
        setFormError(t("video.flowAutoMimicHint"));
        return;
      }
      videoRunMutation.mutate({
        tool: effectiveToolKey,
        provider: videoProvider,
        prompt: videoPrompt.trim() || null,
        negative_prompt: videoNegativePrompt.trim() || null,
        model_name:
          videoProvider === "google_flow_auto"
            ? "google-flow-auto"
            : videoProvider === "google_flow_web"
              ? "google-flow-web"
              : videoProvider === "google_ai_studio_web"
                ? "google-ai-studio-web"
                : videoModel.trim() || null,
        duration_sec: videoDuration,
        aspect_ratio: videoAspectRatio,
        resolution: videoResolution,
        motion_preset: effectiveToolKey === "micro-motion" ? videoMotionPreset : null,
        reference_images: refInputs,
        motion_video: motionVideoPayload,
        global_note: globalNote.trim() || null,
        ai_generation_authorized: true,
        async_mode: videoProvider === "google_flow_auto" || videoProvider === "direct_tuzi_videos",
      });
      return;
    }

    const toUpload = (img: UploadedImage | null): ManualRenderImageInput | null =>
      img ? { kind: "upload", upload_name: img.name, data_url: img.dataUrl } : null;

    const refInputs: ToolReferenceImageInput[] = refImages.map((img) =>
      img.sourceType === "tool_run" && img.sourceRunId
        ? {
            kind: "tool_run",
            source_run_id: img.sourceRunId,
            source_kind: img.sourceOutputKind ?? null,
            upload_name: img.name,
            role: img.role,
          }
        : {
            kind: "upload",
            upload_name: img.name,
            data_url: img.dataUrl,
            role: img.role,
          }
    );

    const focusTargets = focusTargetsText
      .split(/[,，\n]/)
      .map((s) => s.trim())
      .filter(Boolean);

    const usesMainImage = Boolean(activeTool?.requires_after_image);
    if (usesMainImage && !mainImage && !beforeImage) {
      setFormError(t("errors.imageRequired"));
      return;
    }
    if (effectiveToolKey === "ai-retouch" && focusRegions.length === 0 && !maskImage) {
      setFormError(t("errors.regionsRequired"));
      return;
    }
    if (
      effectiveToolKey === "single-area-adjustment" &&
      selectedPartKeys.length === 0 &&
      focusRegions.length === 0 &&
      !maskImage &&
      !promptOverride.trim()
    ) {
      setFormError(t("errors.singleAreaRequired"));
      return;
    }
    if (effectiveToolKey === "free-image" && !freePrompt.trim() && selectedStickers.length === 0) {
      setFormError(t("errors.freeImageRequired"));
      return;
    }
    if (effectiveToolKey === "second-life") {
      if (refInputs.length === 0) {
        setFormError(t("errors.secondLifeImageRequired"));
        return;
      }
      if (!sceneKey && !outfitKey && !hairstyleKey && !poseKey && !globalNote.trim() && !promptOverride.trim()) {
        setFormError(t("errors.secondLifeOptionRequired"));
        return;
      }
    }
    if (effectiveToolKey === "prevsim" && prevsimStages.length === 0) {
      setFormError(t("errors.prevsimStageRequired"));
      return;
    }
    if (effectiveToolKey === "ai-model") {
      const totalAiRefs = refInputs.length;
      if (aiModelMode === "group_photo" && totalAiRefs < 2) {
        setFormError(t("errors.aiModelGroupPhotoRefsRequired"));
        return;
      }
      if (aiModelMode !== "generate_model" && totalAiRefs < 1) {
        setFormError(t("errors.aiModelRefRequired"));
        return;
      }
    }

    const effectiveImageModel =
      (customModelByTool[effectiveToolKey] || imageModelsByTool[effectiveToolKey] || "").trim() || null;

    const payload: ToolRunCreatePayload = {
      tool: effectiveToolKey,
      after_image: usesMainImage ? toUpload(mainImage) : null,
      before_image: usesMainImage ? toUpload(beforeImage) : null,
      mask_image: activeTool?.supports_mask ? toUpload(maskImage) : null,
      focus_targets: focusTargets,
      focus_regions: activeTool?.supports_regions ? focusRegions : [],
      subregion_keys: usesMainImage ? selectedPartKeys : [],
      simulation_track: usesMainImage ? simulationTrack : "auto",
      model_name: effectiveImageModel,
      global_note: globalNote.trim() || null,
      prompt_override: promptOverride.trim() || null,
      sticker_keys: selectedStickers,
      ai_generation_authorized: true,
      async_mode: true,
    };

    if (effectiveToolKey === "single-area-adjustment") {
      payload.selections = selectedPartKeys.map((key) => ({
        key,
        note: selectedParts[key]?.trim() || null,
      }));
      payload.view_angle = viewAngle;
      payload.strength = strength;
    } else if (effectiveToolKey === "free-image") {
      payload.prompt = freePrompt.trim() || null;
      payload.real_skin_mode = realSkinMode;
      payload.reference_images = refInputs;
    } else if (effectiveToolKey === "second-life") {
      payload.reference_images = refInputs;
      payload.scene = sceneKey || null;
      payload.outfit = outfitKey || null;
      payload.hairstyle = hairstyleKey || null;
      payload.pose = poseKey || null;
      payload.style_mode = styleMode.trim() || null;
      payload.angle = angleText.trim() || null;
      payload.shot = shotText.trim() || null;
      payload.bystanders = bystanders.trim() || null;
    } else if (effectiveToolKey === "prevsim") {
      payload.reference_images = refInputs;
      payload.project = prevsimProject.trim() || null;
      payload.improvement_level = prevsimImprovement;
      payload.stages = prevsimStages;
      payload.lock_face = prevsimLockFace;
      payload.before_prompt = beforePrompt.trim() || null;
      payload.during_prompt = duringPrompt.trim() || null;
      payload.after_prompt = afterPrompt.trim() || null;
    } else if (effectiveToolKey === "ai-model") {
      payload.reference_images = refInputs;
      payload.ai_model_mode = aiModelMode;
      payload.ai_model_params = aiModelParams;
    }

    runMutation.mutate(payload);
  };

  const usesMultiRefs = Boolean(activeTool?.supports_reference_images) || isVideoTool;
  const maxRefCount = isVideoTool
    ? (activeVideoTool?.max_reference_images ?? 1)
    : (activeTool?.max_reference_images ?? 3);
  const showsMainCanvas = !isVideoTool && Boolean(activeTool?.requires_after_image);

  const swapMainAndBefore = () => {
    const prevMain = mainImage;
    const prevBefore = beforeImage;
    setMainImage(prevBefore);
    setBeforeImage(prevMain);
    setFocusRegions([]);
    setVisionResult((cur) =>
      cur
        ? {
            ...cur,
            suggested_before_index: cur.suggested_after_index,
            suggested_after_index: cur.suggested_before_index,
          }
        : cur
    );
  };

  useEffect(() => {
    if (!showsMainCanvas) return;
    const onPaste = (e: ClipboardEvent) => {
      const target = e.target as HTMLElement | null;
      if (target && (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.isContentEditable)) {
        return;
      }
      const items = Array.from(e.clipboardData?.items ?? []);
      const imgItem = items.find((it) => it.type.startsWith("image/"));
      const file = imgItem?.getAsFile();
      if (file) {
        e.preventDefault();
        void readFileAsDataUrl(file).then((dataUrl) => {
          setMainImage({ name: file.name || `pasted-${Date.now()}.png`, dataUrl });
          setFocusRegions([]);
          setStageMode("canvas");
        });
      }
    };
    window.addEventListener("paste", onPaste);
    return () => window.removeEventListener("paste", onPaste);
  }, [showsMainCanvas]);

  const handleCanvasDrop = (e: ReactDragEvent<HTMLDivElement>) => {
    e.preventDefault();
    setIsDragOver(false);
    const file = Array.from(e.dataTransfer.files ?? []).find(
      (f) => f.type.startsWith("image/") || /\.(jpe?g|png|webp|heic|heif)$/i.test(f.name)
    );
    if (file) {
      void handleUploadSingle(file, setMainImage, true);
    }
  };

  const displayBoxes = useMemo(() => {
    const list = focusRegions.map((region, index) => ({ region, index, drawing: false }));
    if (drawingBox) {
      list.push({ region: drawingBox.region, index: focusRegions.length, drawing: true });
    }
    return list;
  }, [focusRegions, drawingBox]);

  const providers = catalogQuery.data?.providers ?? {};
  const providerList = Object.values(providers);
  const allProvidersReady = providerList.length > 0 && providerList.every((p) => p.ready);
  const providerTooltip = providerList
    .map((p) => `${p.provider}: ${p.ready ? `${t("providers.ready")} (${p.model})` : p.reason || t("providers.blocked")}`)
    .join("\n");

  const getToolName = (tool: ToolCatalogItem) =>
    t(`catalog.${tool.key}.name` as never, { defaultValue: tool.name });
  const getToolShort = (key: string, fallback?: string) =>
    t(`catalog.${key}.short` as never, { defaultValue: fallback || key });
  const getToolDesc = (tool: ToolCatalogItem) =>
    t(`catalog.${tool.key}.desc` as never, { defaultValue: tool.description });
  const getPartLabel = (part: { key: string; label: string }) =>
    t(`subregions.${part.key}` as never, { defaultValue: part.label });
  const getZoneLabel = (zone: { key: string; label: string }) =>
    t(`zones.${zone.key}` as never, { defaultValue: zone.label });

  const toolNameByKey = useMemo(() => {
    const map: Record<string, string> = {};
    for (const item of tools) map[item.key] = item.name;
    return map;
  }, [tools]);

  const handleDeleteToolRun = (run: ToolRunRecord) => {
    const label = getToolShort(run.tool, toolNameByKey[run.tool]);
    if (!window.confirm(t("studio.deleteRunConfirm", { id: `#${run.id}`, tool: label }))) return;
    deleteMutation.mutate(run.id);
  };

  const handleDeleteVideoRun = (vrun: VideoRunRecord) => {
    const label = getToolShort(vrun.tool, vrun.tool);
    if (!window.confirm(t("studio.deleteRunConfirm", { id: `V#${vrun.id}`, tool: label }))) return;
    videoDeleteMutation.mutate(vrun.id);
  };

  const strengthLabel = useMemo(
    () =>
      t(`strengthShort.${strength}` as never, {
        defaultValue: presets?.single_area.strengths.find((s) => s.key === strength)?.label ?? strength,
      }),
    [presets, strength, t]
  );

  const visionSuggestsSwap = Boolean(
    mainImage &&
      beforeImage &&
      visionResult &&
      visionResult.suggested_before_index === 0 &&
      visionResult.suggested_after_index === 1
  );

  const selectTool = (key: string) => {
    setLocalToolKey(key);
    setStageMode("canvas");
    setFormError(null);
    if (searchParams.get("tool")) {
      setSearchParams({ tool: key }, { replace: true });
    }
  };

  const inspectSourceToolRun = (sourceRunId: number, sourceTool?: string) => {
    if (isVideoTool) {
      const targetKey = sourceTool && !VIDEO_TOOL_KEYS.has(sourceTool) ? sourceTool : "single-area-adjustment";
      setLocalToolKey(targetKey);
      if (searchParams.get("tool")) {
        setSearchParams({ tool: targetKey }, { replace: true });
      }
    }
    setSelectedRunId(sourceRunId);
    setStageMode("result");
    setFormError(null);
  };

  const handleHandoffToPreview = (run: ToolRunRecord, targetTool: "second-life" | "micro-motion") => {
    const chosenKind = pickHandoffOutputKind(run);
    if (!chosenKind) {
      setFormError(t("handoff.noOutputError"));
      return;
    }
    const previewUrl =
      run.output_refs.find((r) => r.kind === chosenKind)?.url || toolRunFileUrl(run.id, chosenKind);
    setRefImages([
      {
        id: `handoff-${run.id}-${chosenKind}-${Date.now()}`,
        name: `step1-run-${run.id}.png`,
        dataUrl: previewUrl,
        role: "identity",
        sourceType: "tool_run",
        sourceRunId: run.id,
        sourceOutputKind: chosenKind,
        sourceTool: run.tool,
        sourceTargets: run.focus_targets,
      },
    ]);
    setPromptOverride("");
    if (targetTool === "second-life" && !sceneKey && !outfitKey && !hairstyleKey && !poseKey) {
      const scenes = presets?.second_life.scene ?? [];
      const defaultScene = scenes.find((opt) => opt.key === "coffee_shop")?.key ?? scenes[0]?.key ?? "";
      if (defaultScene) setSceneKey(defaultScene);
    }
    selectTool(targetTool);
  };

  const activeHandoffRef = useMemo(
    () => refImages.find((img) => img.sourceType === "tool_run" && img.sourceRunId),
    [refImages]
  );

  const runs = historyQuery.data ?? [];

  return (
    <div className="studio-shell" data-testid="tool-center-page">
      {/* Compact Studio Header + Grouped Tool Selector */}
      <div className="studio-header">
        <div className="studio-header-top">
          <div className="studio-title-wrap">
            <h1 className="studio-title">{t("title")}</h1>
            {activeTool && <span className="studio-tool-desc">{getToolDesc(activeTool)}</span>}
            {activeVideoTool && (
              <span className="studio-tool-desc">
                {t(`catalog.${activeVideoTool.key}.desc` as never, { defaultValue: activeVideoTool.description })}
              </span>
            )}
          </div>
          <div className="studio-header-badges">
            {isVideoTool ? (
              <span
                className="badge"
                data-testid="video-provider-badge"
                style={
                  videoProvider === "google_flow_auto"
                    ? {
                        background: videoCatalogQuery.data?.providers.google_flow_auto?.ready !== false ? "var(--ok-50)" : "var(--amber-50)",
                        color: videoCatalogQuery.data?.providers.google_flow_auto?.ready !== false ? "var(--ok)" : "var(--amber-ink)",
                        borderColor: videoCatalogQuery.data?.providers.google_flow_auto?.ready !== false ? "var(--ok-100)" : "var(--amber-200)",
                      }
                    : isWebHandoffProvider(videoProvider)
                      ? {
                          background: "var(--ok-50)",
                          color: "var(--ok)",
                          borderColor: "var(--ok-100)",
                        }
                      : {
                          background: videoCatalogQuery.data?.providers.direct_tuzi_videos?.ready ? "var(--ok-50)" : "var(--amber-50)",
                          color: videoCatalogQuery.data?.providers.direct_tuzi_videos?.ready ? "var(--ok)" : "var(--amber-ink)",
                          borderColor: videoCatalogQuery.data?.providers.direct_tuzi_videos?.ready ? "var(--ok-100)" : "var(--amber-200)",
                        }
                }
              >
                <span
                  className="dot"
                  style={{
                    background:
                      videoProvider === "google_flow_auto"
                        ? videoCatalogQuery.data?.providers.google_flow_auto?.ready !== false
                          ? "var(--ok)"
                          : "var(--amber)"
                        : isWebHandoffProvider(videoProvider) ||
                            videoCatalogQuery.data?.providers.direct_tuzi_videos?.ready
                          ? "var(--ok)"
                          : "var(--amber)",
                  }}
                />
                {videoProvider === "google_flow_auto"
                  ? videoCatalogQuery.data?.providers.google_flow_auto?.ready !== false
                    ? t("video.providerFlowAutoReady")
                    : t("video.providerFlowAutoBlocked")
                  : videoProvider === "google_flow_web"
                    ? t("video.providerFlowWebReady")
                    : videoProvider === "google_ai_studio_web"
                      ? t("video.providerWebReady")
                      : videoCatalogQuery.data?.providers.direct_tuzi_videos?.ready
                        ? t("video.providerReady")
                        : t("video.providerBlocked")}
              </span>
            ) : providerList.length > 0 && (
              <span
                className="badge"
                style={{
                  background: allProvidersReady ? "var(--ok-50)" : "var(--amber-50)",
                  color: allProvidersReady ? "var(--ok)" : "var(--amber-ink)",
                  borderColor: allProvidersReady ? "var(--ok-100)" : "var(--amber-200)",
                }}
                title={providerTooltip}
              >
                <span className="dot" style={{ background: allProvidersReady ? "var(--ok)" : "var(--amber)" }} />
                {allProvidersReady ? t("providers.summaryReady") : t("providers.summaryBlocked")}
              </span>
            )}
          </div>
        </div>

        <div className="studio-tool-bar" role="tablist" aria-label={t("tools.sectionTitle")}>
          <div className="studio-tool-group">
            <span className="studio-tool-group-label">{t("tools.groupRefine")}</span>
            {groupedTools.refine.map((tool) => {
              const active = tool.key === effectiveToolKey;
              return (
                <button
                  key={tool.key}
                  type="button"
                  role="tab"
                  aria-selected={active}
                  className={`studio-tool-pill${active ? " active" : ""}`}
                  data-testid={`tool-tab-${tool.key}`}
                  title={getToolDesc(tool)}
                  onClick={() => selectTool(tool.key)}
                >
                  {getToolName(tool)}
                </button>
              );
            })}
          </div>
          <span className="studio-tool-divider" aria-hidden="true" />
          <div className="studio-tool-group">
            <span className="studio-tool-group-label">{t("tools.groupCreative")}</span>
            {groupedTools.creative.map((tool) => {
              const active = tool.key === effectiveToolKey;
              return (
                <button
                  key={tool.key}
                  type="button"
                  role="tab"
                  aria-selected={active}
                  className={`studio-tool-pill${active ? " active" : ""}`}
                  data-testid={`tool-tab-${tool.key}`}
                  title={getToolDesc(tool)}
                  onClick={() => selectTool(tool.key)}
                >
                  {getToolName(tool)}
                </button>
              );
            })}
          </div>
          {videoTools.length > 0 && (
            <>
              <span className="studio-tool-divider" aria-hidden="true" />
              <div className="studio-tool-group">
                <span className="studio-tool-group-label">{t("tools.groupVideo")}</span>
                {videoTools.map((vtool) => {
                  const active = vtool.key === effectiveToolKey;
                  return (
                    <button
                      key={vtool.key}
                      type="button"
                      role="tab"
                      aria-selected={active}
                      className={`studio-tool-pill${active ? " active" : ""}`}
                      data-testid={`tool-tab-${vtool.key}`}
                      title={vtool.description}
                      onClick={() => selectTool(vtool.key)}
                    >
                      {t(`catalog.${vtool.key}.name` as never, { defaultValue: vtool.name })}
                    </button>
                  );
                })}
              </div>
            </>
          )}
        </div>
      </div>

      {/* Three-Pane Studio Workspace: Filmstrip | Center Dark Stage | Right Parameter Inspector */}
      <div className="studio-workspace">
        {/* Pane 1: Left Run History Filmstrip */}
        <aside className="studio-filmstrip" aria-label={t("history.title")}>
          <div className="studio-filmstrip-head">
            <span>{t("studio.historyTitle")}</span>
            <button
              type="button"
              className="studio-icon-mini"
              title={t("common.refresh")}
              aria-label={t("common.refresh")}
              onClick={() => void (isVideoTool ? videoHistoryQuery.refetch() : historyQuery.refetch())}
            >
              <Ico name="refresh" size={12} />
            </button>
          </div>
          <div className="studio-filmstrip-list" data-testid="tool-history-table">
            {isVideoTool ? (
              videoRuns.length === 0 ? (
                <div className="studio-filmstrip-empty">{t("studio.historyEmptyShort")}</div>
              ) : (
                videoRuns.map((vrun) => {
                  const tone = statusBadgeStyle(vrun.status);
                  const isSelected = stageMode === "result" && inspectedVideoRun?.id === vrun.id;
                  return (
                    <div
                      key={`v-${vrun.id}`}
                      className={`studio-film-card${isSelected ? " active" : ""}`}
                      data-testid={`filmstrip-video-card-${vrun.id}`}
                    >
                      <button
                        type="button"
                        className={`studio-film-item${isSelected ? " active" : ""}`}
                        onClick={() => {
                          setSelectedVideoRunId(vrun.id);
                          setStageMode("result");
                        }}
                      >
                        <span className="studio-film-thumb">
                          <Ico name={isActiveStatus(vrun.status) ? "refresh" : "eye"} size={15} />
                          <span
                            className="studio-film-dot"
                            data-status={vrun.status}
                            style={{ background: tone.dot }}
                          />
                        </span>
                        <span className="studio-film-meta">
                          <span className="studio-film-id">V#{vrun.id}</span>
                          <span className="studio-film-tool">{getToolShort(vrun.tool, vrun.tool)}</span>
                        </span>
                      </button>
                      {!isActiveStatus(vrun.status) && (
                        <button
                          type="button"
                          className="studio-film-del"
                          data-testid={`filmstrip-video-delete-${vrun.id}`}
                          title={t("studio.deleteRunTitle", { id: `V#${vrun.id}` })}
                          aria-label={t("studio.deleteRunTitle", { id: `V#${vrun.id}` })}
                          disabled={deletingVideoRunId === vrun.id}
                          onClick={() => handleDeleteVideoRun(vrun)}
                        >
                          <Ico name="x" size={10} />
                        </button>
                      )}
                    </div>
                  );
                })
              )
            ) : runs.length === 0 ? (
              <div className="studio-filmstrip-empty">{t("studio.historyEmptyShort")}</div>
            ) : (
              runs.map((run) => {
                const tone = statusBadgeStyle(run.status);
                const isSelected = stageMode === "result" && inspectedRun?.id === run.id;
                const thumbUrl = pickFilmstripThumb(run);
                return (
                  <div
                    key={run.id}
                    className={`studio-film-card${isSelected ? " active" : ""}`}
                    data-testid={`filmstrip-card-${run.id}`}
                  >
                    <button
                      type="button"
                      className={`studio-film-item${isSelected ? " active" : ""}`}
                      onClick={() => {
                        setSelectedRunId(run.id);
                        setStageMode("result");
                      }}
                    >
                      <span className="studio-film-thumb">
                        {thumbUrl ? (
                          <img src={thumbUrl} alt={`#${run.id}`} loading="lazy" />
                        ) : (
                          <Ico name={isActiveStatus(run.status) ? "refresh" : "image"} size={16} />
                        )}
                        <span
                          className="studio-film-dot"
                          data-status={run.status}
                          style={{ background: tone.dot }}
                          title={t(`result.status.${run.status}` as never, { defaultValue: run.status })}
                        />
                      </span>
                      <span className="studio-film-meta">
                        <span className="studio-film-id">#{run.id}</span>
                        <span className="studio-film-tool">{getToolShort(run.tool, toolNameByKey[run.tool])}</span>
                      </span>
                    </button>
                    {!isActiveStatus(run.status) && (
                      <button
                        type="button"
                        className="studio-film-del"
                        data-testid={`filmstrip-delete-${run.id}`}
                        title={t("studio.deleteRunTitle", { id: `#${run.id}` })}
                        aria-label={t("studio.deleteRunTitle", { id: `#${run.id}` })}
                        disabled={deletingRunId === run.id}
                        onClick={() => handleDeleteToolRun(run)}
                      >
                        <Ico name="x" size={10} />
                      </button>
                    )}
                  </div>
                );
              })
            )}
          </div>
        </aside>

        {/* Pane 2: Center Neutral-Dark Portrait Stage */}
        <section className="studio-stage-col">
          <div className="studio-stage-bar">
            <div className="studio-mode-switch">
              <button
                type="button"
                className={`studio-mode-btn${stageMode === "canvas" ? " active" : ""}`}
                data-testid="studio-mode-canvas"
                onClick={() => setStageMode("canvas")}
              >
                <Ico name="image" size={12} />
                <span>{t("studio.tabCanvas")}</span>
              </button>
              <button
                type="button"
                className={`studio-mode-btn${stageMode === "result" ? " active" : ""}`}
                data-testid="studio-mode-result"
                disabled={isVideoTool ? !inspectedVideoRun : !inspectedRun}
                onClick={() => setStageMode("result")}
              >
                <Ico name="eye" size={12} />
                <span>
                  {t("studio.tabResult")}
                  {isVideoTool
                    ? inspectedVideoRun ? ` V#${inspectedVideoRun.id}` : ""
                    : inspectedRun ? ` #${inspectedRun.id}` : ""}
                </span>
              </button>
            </div>

            {stageMode === "canvas" && showsMainCanvas && (
              <div className="studio-stage-actions">
                <label className="btn sm">
                  <Ico name="plus" size={11} />
                  <span>{t("upload.chooseFile")}</span>
                  <input
                    type="file"
                    accept={ACCEPT}
                    style={{ display: "none" }}
                    data-testid="tool-main-image-input"
                    onChange={(e) => {
                      void handleUploadSingle(e.target.files?.[0] ?? null, setMainImage, true);
                      e.target.value = "";
                    }}
                  />
                </label>
                {mainImage && (
                  <button
                    type="button"
                    className="btn sm ghost"
                    onClick={() => {
                      setMainImage(null);
                      setFocusRegions([]);
                    }}
                  >
                    {t("upload.clear")}
                  </button>
                )}
                <label className="btn sm ghost">
                  <Ico name="plus" size={11} />
                  <span>{t("upload.beforeImage")}</span>
                  <input
                    type="file"
                    accept={ACCEPT}
                    style={{ display: "none" }}
                    data-testid="tool-before-image-input"
                    onChange={(e) => {
                      void handleUploadSingle(e.target.files?.[0] ?? null, setBeforeImage);
                      e.target.value = "";
                    }}
                  />
                </label>
                {beforeImage && (
                  <div className="tool-center-before-pill" data-testid="tool-before-preview">
                    <img src={beforeImage.dataUrl} alt={beforeImage.name} />
                    <span className="meta" style={{ maxWidth: 96, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                      {beforeImage.name}
                    </span>
                    <button type="button" className="btn sm ghost" onClick={() => setBeforeImage(null)}>
                      <Ico name="x" size={10} />
                    </button>
                  </div>
                )}
                {mainImage && beforeImage && (
                  <button
                    type="button"
                    className="btn sm"
                    data-testid="tool-swap-images-btn"
                    onClick={swapMainAndBefore}
                  >
                    <Ico name="refresh" size={11} />
                    <span>{t("upload.swapBeforeAfter")}</span>
                  </button>
                )}
                <button
                  type="button"
                  className="btn sm cyan"
                  data-testid="tool-vision-analyze-btn"
                  disabled={(!mainImage && !beforeImage) || visionMutation.isPending}
                  onClick={() => {
                    if (!mainImage && !beforeImage) {
                      setVisionError(t("vision.needImage"));
                      return;
                    }
                    setVisionError(null);
                    visionMutation.mutate();
                  }}
                >
                  <Ico name="sparkles" size={11} />
                  <span>{visionMutation.isPending ? t("vision.analyzing") : t("vision.analyzeBtn")}</span>
                </button>
              </div>
            )}

            {stageMode === "canvas" && usesMultiRefs && (
              <div className="studio-stage-actions">
                <label className={`btn sm primary${refImages.length >= maxRefCount ? " disabled" : ""}`}>
                  <Ico name="plus" size={11} />
                  <span>{t("upload.addReference")} ({refImages.length}/{maxRefCount})</span>
                  <input
                    type="file"
                    accept={ACCEPT}
                    style={{ display: "none" }}
                    data-testid="tool-ref-image-input"
                    disabled={refImages.length >= maxRefCount}
                    onChange={(e) => {
                      void handleAddReference(e.target.files?.[0] ?? null);
                      e.target.value = "";
                    }}
                  />
                </label>
              </div>
            )}

            {stageMode === "result" && (
              <div className="studio-stage-actions">
                <button type="button" className="btn sm" onClick={() => setStageMode("canvas")}>
                  <Ico name="edit" size={11} />
                  <span>{t("studio.backToCanvas")}</span>
                </button>
              </div>
            )}
          </div>

          <div className="studio-stage-scroll">
            {stageMode === "result" && isVideoTool && inspectedVideoRun ? (
              <div key={`vresult-${inspectedVideoRun.id}`} className="ll-stage-enter">
                <VideoResultCard
                  key={`vcard-${inspectedVideoRun.id}`}
                  run={inspectedVideoRun}
                  secondaryEditPresets={videoCatalogQuery.data?.presets.secondary_edit_presets ?? []}
                  flowAutoReady={videoCatalogQuery.data?.providers.google_flow_auto?.ready !== false}
                  syncing={videoSyncMutation.isPending}
                  cancelling={videoCancelMutation.isPending}
                  attaching={videoAttachMutation.isPending}
                  savingUrl={videoSaveUrlMutation.isPending}
                  autoEditing={videoFlowEditMutation.isPending}
                  onSync={(id) => videoSyncMutation.mutate(id)}
                  onCancel={(id) => videoCancelMutation.mutate(id)}
                  onAttachVideo={(id, file) => videoAttachMutation.mutate({ runId: id, file })}
                  onSaveExternalUrl={(id, externalUrl) =>
                    videoSaveUrlMutation.mutateAsync({ runId: id, externalUrl })
                  }
                  onTriggerFlowEdit={(id, presetKey, instruction) =>
                    videoFlowEditMutation.mutate({ runId: id, presetKey, instruction })
                  }
                  onInspectSourceToolRun={inspectSourceToolRun}
                />
              </div>
            ) : stageMode === "result" && !isVideoTool && inspectedRun ? (
              <div key={`result-${inspectedRun.id}`} className="ll-stage-enter">
                <ResultAuditCard
                  run={inspectedRun}
                  cancelling={cancelMutation.isPending}
                  retrying={retryMutation.isPending}
                  onCancel={(id) => cancelMutation.mutate(id)}
                  onRetry={(id) => retryMutation.mutate(id)}
                  onHandoffToPreview={handleHandoffToPreview}
                  onInspectSourceToolRun={inspectSourceToolRun}
                />
              </div>
            ) : (
              <div className="studio-canvas-stack ll-stage-enter">
                {showsMainCanvas && (
                  <>
                    <div className="studio-pedestal-wrap">
                      <div
                        className={`studio-dark-canvas${mainImage ? " has-image" : ""}${isDragOver ? " drag-active" : ""}${visionMutation.isPending ? " is-scanning" : ""}`}
                        onDragOver={(e) => {
                          e.preventDefault();
                          if (!isDragOver) setIsDragOver(true);
                        }}
                        onDragLeave={() => setIsDragOver(false)}
                        onDrop={handleCanvasDrop}
                      >
                        <div className="studio-dark-viewport">
                          {mainImage ? (
                            <img src={mainImage.dataUrl} alt={mainImage.name} className="studio-stage-img" />
                          ) : (
                            <div key={`empty-${effectiveToolKey}`} className="studio-empty-stage ll-module-visual-enter">
                              <img
                                src={activeVisual.img}
                                alt=""
                                className="studio-empty-cutout ll-cutout-img"
                              />
                              <div className="studio-empty-title">
                                {isDragOver ? t("upload.dropActive") : t("upload.mainImage")}
                              </div>
                              <div className="studio-empty-sub">{t("upload.dropHint")}</div>
                            </div>
                          )}
                          {mainImage && activeTool?.supports_regions && (
                            <div
                              className="manual-focus-layer"
                              data-testid="tool-focus-layer"
                              onPointerDown={startDraw}
                              onPointerMove={moveDraw}
                              onPointerUp={finishDraw}
                              onPointerCancel={() => setDrawingBox(null)}
                              title={t("upload.drawHint")}
                            >
                              {displayBoxes.map(({ region, index, drawing }) =>
                                region.width > 0 && region.height > 0 ? (
                                  <span
                                    key={`${index}-${drawing ? "drawing" : "saved"}`}
                                    className={`manual-focus-box${drawing ? " drawing" : ""}`}
                                    data-index={index + 1}
                                    style={{
                                      left: `${region.x * 100}%`,
                                      top: `${region.y * 100}%`,
                                      width: `${region.width * 100}%`,
                                      height: `${region.height * 100}%`,
                                    }}
                                  />
                                ) : null
                              )}
                            </div>
                          )}
                        </div>

                        {activeTool?.supports_regions && (
                          <div className="studio-dark-foot">
                            <span>{t("upload.regionCount", { count: focusRegions.length })} · {t("upload.drawHint")}</span>
                            {focusRegions.length > 0 && (
                              <button
                                type="button"
                                className="studio-dark-clear-btn"
                                onClick={() => setFocusRegions([])}
                              >
                                {t("upload.clearRegions")}
                              </button>
                            )}
                          </div>
                        )}
                      </div>
                      <div className="ll-electric-blue-ring" aria-hidden="true" />
                    </div>

                    {visionError && (
                      <div style={{ fontSize: 12, color: "var(--err)", padding: "8px 12px", background: "var(--err-50)", borderRadius: 8, border: "1px solid var(--err-100)" }}>
                        {visionError}
                      </div>
                    )}

                    {visionResult && (
                      <div className="studio-vision-card" data-testid="tool-vision-result">
                        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                          <strong style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                            <Ico name="sparkles" size={13} style={{ color: "var(--cyan-ink)" }} />
                            <span>{t("vision.resultTitle")}</span>
                          </strong>
                          <span
                            className="badge"
                            style={{
                              background:
                                visionResult.workflow_track === "needs_phase_confirm"
                                  ? "var(--amber-50)"
                                  : visionResult.workflow_track === "preop_simulation"
                                    ? "var(--cyan-50)"
                                    : "var(--ok-50)",
                              color:
                                visionResult.workflow_track === "needs_phase_confirm"
                                  ? "var(--amber-ink)"
                                  : visionResult.workflow_track === "preop_simulation"
                                    ? "var(--cyan-ink)"
                                    : "var(--ok)",
                              borderColor: "var(--line-2)",
                            }}
                          >
                            {visionResult.workflow_track === "postop_refine"
                              ? t("vision.trackPostop")
                              : visionResult.workflow_track === "preop_simulation"
                                ? t("vision.trackPreop")
                                : t("vision.trackConfirm")}
                          </span>
                        </div>
                        <div style={{ color: "var(--ink-2)" }}>{visionResult.overall_summary}</div>
                        <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                          {visionResult.images.map((im) => (
                            <span key={im.index} className="badge" style={{ background: "#fff", color: "var(--ink-2)", borderColor: "var(--line)" }}>
                              #{im.index} {im.filename}:{" "}
                              {im.phase === "before"
                                ? t("vision.phaseBefore")
                                : im.phase === "after"
                                  ? t("vision.phaseAfter")
                                  : im.phase === "intraop"
                                    ? t("vision.phaseIntraop")
                                    : t("vision.phaseUncertain")}{" "}
                              ({Math.round(im.confidence * 100)}%) · {im.view}
                            </span>
                          ))}
                        </div>
                        {visionSuggestsSwap && (
                          <div className="studio-vision-alert" data-testid="tool-vision-swap-bar">
                            <span>{t("vision.reversedHint")}</span>
                            <button
                              type="button"
                              className="btn sm amber"
                              data-testid="vision-swap-btn"
                              onClick={swapMainAndBefore}
                            >
                              {t("vision.swapNow")}
                            </button>
                          </div>
                        )}
                        {visionResult.needs_phase_confirm && (
                          <div className="studio-vision-alert" data-testid="tool-vision-confirm-bar">
                            <span>{t("vision.confirmPrompt")}</span>
                            <button
                              type="button"
                              className="btn sm"
                              data-testid="vision-confirm-postop"
                              onClick={() => {
                                setSimulationTrack("postop_refine");
                                setVisionResult((cur) => (cur ? { ...cur, workflow_track: "postop_refine", needs_phase_confirm: false } : cur));
                              }}
                            >
                              {t("vision.confirmPostop")}
                            </button>
                            <button
                              type="button"
                              className="btn sm primary"
                              data-testid="vision-confirm-preop"
                              onClick={() => {
                                setSimulationTrack("preop_simulation");
                                setVisionResult((cur) => (cur ? { ...cur, workflow_track: "preop_simulation", needs_phase_confirm: false } : cur));
                              }}
                            >
                              {t("vision.confirmPreop")}
                            </button>
                          </div>
                        )}
                        {visionResult.recommended_subregions.length > 0 && (
                          <div style={{ fontSize: 11.5, color: "var(--ink-3)" }}>
                            {t("vision.recommendedCount", { count: visionResult.recommended_subregions.length })}
                          </div>
                        )}
                      </div>
                    )}

                    {/* Per-box label & instruction list */}
                    {activeTool?.supports_regions && focusRegions.length > 0 && (
                      <div className="tool-center-box-list" data-testid="tool-region-list">
                        {focusRegions.map((region, idx) => (
                          <div key={idx} className="tool-center-box-item">
                            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                              <span className="badge" style={{ background: "var(--amber-50)", color: "var(--amber-ink)", borderColor: "var(--amber-200)" }}>
                                #{idx + 1} ({Math.round(region.x * 100)}%, {Math.round(region.y * 100)}%, {Math.round(region.width * 100)}×{Math.round(region.height * 100)}%)
                              </span>
                              <button
                                type="button"
                                className="btn sm danger"
                                onClick={() => setFocusRegions((prev) => prev.filter((_, i) => i !== idx))}
                              >
                                {t("upload.removeRegion")}
                              </button>
                            </div>
                            <input
                              type="text"
                              className="input"
                              value={region.label ?? ""}
                              placeholder={t("upload.regionLabelPlaceholder")}
                              aria-label={`Box ${idx + 1} label`}
                              onChange={(e) =>
                                setFocusRegions((prev) =>
                                  prev.map((r, i) => (i === idx ? { ...r, label: e.target.value } : r))
                                )
                              }
                            />
                            {activeTool.supports_region_instructions && (
                              <textarea
                                rows={2}
                                value={region.instruction ?? ""}
                                placeholder={t("upload.regionInstructionPlaceholder")}
                                aria-label={`Box ${idx + 1} instruction`}
                                onChange={(e) =>
                                  setFocusRegions((prev) =>
                                    prev.map((r, i) => (i === idx ? { ...r, instruction: e.target.value } : r))
                                  )
                                }
                              />
                            )}
                          </div>
                        ))}
                      </div>
                    )}
                  </>
                )}

                {usesMultiRefs && (
                  <div className="studio-ref-stage">
                    {effectiveToolKey === "prevsim" && (
                      <div className="studio-role-notice">
                        <Ico name="sparkles" size={13} />
                        <span>{t("prevsim.roleNotice")}</span>
                      </div>
                    )}
                    {effectiveToolKey === "ai-model" && aiModelMode === "group_photo" && (
                      <div className="studio-role-notice">
                        <Ico name="sparkles" size={13} />
                        <span>{t("aiModel.groupPhotoHint")}</span>
                      </div>
                    )}
                    {isVideoTool && (
                      <div className="studio-role-notice">
                        <Ico name="sparkles" size={13} />
                        <span>
                          {effectiveToolKey === "motion-mimic"
                            ? t("video.ruleMimic")
                            : t("video.badgeIsolated")}
                        </span>
                      </div>
                    )}

                    {activeHandoffRef &&
                      (effectiveToolKey === "second-life" || effectiveToolKey === "micro-motion") && (
                        <div className="studio-lineage-banner" data-testid="step2-canvas-lineage">
                          <span>
                            {t("handoff.canvasBanner", {
                              id: activeHandoffRef.sourceRunId,
                              targets: formatTargetsSuffix(activeHandoffRef.sourceTargets),
                            })}
                          </span>
                          <button
                            type="button"
                            className="btn sm ghost"
                            data-testid="step2-back-to-step1"
                            onClick={() =>
                              inspectSourceToolRun(
                                activeHandoffRef.sourceRunId as number,
                                activeHandoffRef.sourceTool
                              )
                            }
                          >
                            {t("handoff.backToStep1", { id: activeHandoffRef.sourceRunId })}
                          </button>
                        </div>
                      )}

                    {refImages.length === 0 ? (
                      <div className="studio-pedestal-wrap">
                        <div className="studio-dark-canvas">
                          <div className="studio-dark-viewport">
                            <div key={`ref-empty-${effectiveToolKey}`} className="studio-empty-stage ll-module-visual-enter">
                              <img
                                src={activeVisual.img}
                                alt=""
                                className="studio-empty-cutout ll-cutout-img"
                              />
                              <div className="studio-empty-title">
                                {isVideoTool
                                  ? t("video.emptyTitle")
                                  : t("upload.referenceImages", { max: maxRefCount })}
                              </div>
                              <div className="studio-empty-sub">
                                {isVideoTool ? t("video.emptySub") : t("studio.refStageEmpty")}
                              </div>
                            </div>
                          </div>
                        </div>
                        <div className="ll-electric-blue-ring" aria-hidden="true" />
                      </div>
                    ) : (
                      <div className="studio-ref-grid">
                        {refImages.map((img) => (
                          <div key={img.id} className="studio-ref-tile">
                            <div className="studio-ref-img-wrap">
                              <img src={img.dataUrl} alt={img.name} />
                            </div>
                            <div className="studio-ref-tile-meta">
                              <span title={img.name}>{img.name}</span>
                              <button
                                type="button"
                                className="btn sm danger"
                                onClick={() => setRefImages((prev) => prev.filter((item) => item.id !== img.id))}
                              >
                                {t("upload.clear")}
                              </button>
                            </div>
                            {img.sourceType === "tool_run" && img.sourceRunId && (
                              <span
                                className="badge"
                                data-testid="ref-handoff-badge"
                                style={{
                                  justifySelf: "start",
                                  background: "var(--cyan-50)",
                                  color: "var(--cyan-ink)",
                                  borderColor: "var(--cyan-200)",
                                }}
                              >
                                {t("handoff.refBadge", { id: img.sourceRunId })}
                              </span>
                            )}
                            {effectiveToolKey === "prevsim" && (
                              <select
                                className="select"
                                value={img.role}
                                aria-label={`${img.name} ${t("upload.refRoleLabel")}`}
                                onChange={(e) =>
                                  setRefImages((prev) =>
                                    prev.map((item) => (item.id === img.id ? { ...item, role: e.target.value } : item))
                                  )
                                }
                              >
                                <option value="identity">{t("prevsim.roles.identity")}</option>
                                <option value="before">{t("prevsim.roles.before")}</option>
                                <option value="during">{t("prevsim.roles.during")}</option>
                                <option value="after">{t("prevsim.roles.after")}</option>
                              </select>
                            )}
                            {effectiveToolKey === "ai-model" && (
                              <select
                                className="select"
                                value={img.role}
                                aria-label={`${img.name} ${t("upload.refRoleLabel")}`}
                                onChange={(e) =>
                                  setRefImages((prev) =>
                                    prev.map((item) => (item.id === img.id ? { ...item, role: e.target.value } : item))
                                  )
                                }
                              >
                                <option value="identity">{t("aiModel.roles.identity")}</option>
                                <option value="person_a">{t("aiModel.roles.person_a")}</option>
                                <option value="person_b">{t("aiModel.roles.person_b")}</option>
                                <option value="background">{t("aiModel.roles.background")}</option>
                                <option value="style_reference">{t("aiModel.roles.style_reference")}</option>
                              </select>
                            )}
                          </div>
                        ))}
                      </div>
                    )}

                    {effectiveToolKey === "motion-mimic" && (
                      <div className="studio-video-ref-box" data-testid="video-motion-box">
                        <strong style={{ fontSize: 12 }}>{t("video.motionVideoTitle")}</strong>
                        <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
                          <label className="btn sm primary">
                            <Ico name="plus" size={11} />
                            <span>{t("video.motionVideoUpload")}</span>
                            <input
                              type="file"
                              accept={VIDEO_ACCEPT}
                              style={{ display: "none" }}
                              data-testid="video-motion-input"
                              onChange={(e) => {
                                const file = e.target.files?.[0];
                                e.target.value = "";
                                if (file) {
                                  void readFileAsDataUrl(file).then((dataUrl) => {
                                    setMotionVideoFile({ name: file.name, dataUrl });
                                    setMotionVideoUrl("");
                                  });
                                }
                              }}
                            />
                          </label>
                          {motionVideoFile && (
                            <>
                              <span className="badge">{motionVideoFile.name}</span>
                              <button
                                type="button"
                                className="btn sm ghost"
                                onClick={() => setMotionVideoFile(null)}
                              >
                                {t("upload.clear")}
                              </button>
                            </>
                          )}
                        </div>
                        <input
                          type="url"
                          className="input"
                          value={motionVideoUrl}
                          disabled={Boolean(motionVideoFile)}
                          placeholder={t("video.motionVideoUrlPlaceholder")}
                          data-testid="video-motion-url-input"
                          onChange={(e) => setMotionVideoUrl(e.target.value)}
                        />
                      </div>
                    )}
                  </div>
                )}
              </div>
            )}
          </div>
        </section>

        {/* Pane 3: Right Independent-Scroll Prescription Inspector + Stepped Black CTA Footer */}
        <aside className="studio-inspector" aria-label={t("studio.inspectorTitle")}>
          <div className="studio-inspector-head">
            <div className="studio-presc-head-left">
              <span className="ll-mono-idx">{activeVisual.idx} · {activeVisual.code}</span>
              <div className="studio-inspector-title">
                <span>
                  {activeVideoTool
                    ? t(`catalog.${activeVideoTool.key}.name` as never, { defaultValue: activeVideoTool.name })
                    : activeTool
                      ? getToolName(activeTool)
                      : effectiveToolKey}
                </span>
              </div>
              <span className="studio-inspector-tool-tag">{t("studio.inspectorTitle")}</span>
            </div>
            <div key={`thumb-${effectiveToolKey}`} className="studio-presc-thumb ll-presc-thumb-enter" aria-hidden="true">
              <img src={activeVisual.img} alt="" className="ll-cutout-img" />
            </div>
          </div>

          <div className="studio-inspector-body" data-testid="tool-center-scroll">
            {/* Single-Area Adjustment Controls */}
            {effectiveToolKey === "single-area-adjustment" && presets && (
              <div style={{ display: "grid", gap: 14 }}>
                <div style={{ display: "grid", gridTemplateColumns: "repeat(2, minmax(0, 1fr))", gap: 8 }}>
                  <label className="tool-center-field">
                    <span>{t("singleArea.viewAngle")}</span>
                    <select className="select" value={viewAngle} onChange={(e) => setViewAngle(e.target.value)}>
                      {presets.single_area.views.map((v) => (
                        <option key={v.key} value={v.key}>{t(`views.${v.key}` as never, { defaultValue: v.label })}</option>
                      ))}
                    </select>
                  </label>
                  <label className="tool-center-field">
                    <span>{t("singleArea.trackLabel")}</span>
                    <select
                      className="select"
                      data-testid="single-area-track-select"
                      value={simulationTrack}
                      onChange={(e) => setSimulationTrack(e.target.value as "auto" | "postop_refine" | "preop_simulation")}
                    >
                      <option value="auto">{t("singleArea.trackAuto")}</option>
                      <option value="postop_refine">{t("singleArea.trackPostop")}</option>
                      <option value="preop_simulation">{t("singleArea.trackPreop")}</option>
                    </select>
                  </label>
                </div>

                {/* LANLANLI Square-Tick Intensity Ruler (Single Clean Control) */}
                <div className="tool-center-field">
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                    <span style={{ fontWeight: 600 }}>{t("singleArea.strength")}</span>
                    <span style={{ fontFamily: "var(--mono)", fontSize: 11, color: "var(--ink-1)" }}>{strengthLabel}</span>
                  </div>
                  <div className="ll-ruler" role="radiogroup" aria-label={t("singleArea.strength")}>
                    <div className="ll-ruler-line" />
                    {presets.single_area.strengths.map((s) => (
                      <button
                        key={s.key}
                        type="button"
                        role="radio"
                        aria-checked={strength === s.key}
                        className={`ll-ruler-stop${strength === s.key ? " active" : ""}`}
                        onClick={() => setStrength(s.key)}
                      >
                        <span>{t(`strengthShort.${s.key}` as never, { defaultValue: s.label })}</span>
                        <span className="ll-ruler-sq" />
                      </button>
                    ))}
                  </div>
                </div>

                <div style={{ display: "grid", gap: 8 }}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                    <span style={{ fontWeight: 600, fontSize: 12 }}>
                      {t("singleArea.partsTitle", { count: allSubregions.length })}
                    </span>
                  </div>
                  <input
                    type="search"
                    className="input"
                    value={partSearch}
                    placeholder={t("singleArea.searchParts")}
                    onChange={(e) => setPartSearch(e.target.value)}
                  />
                  {subregionsTaxonomy && (
                    <div style={{ display: "flex", gap: 5, flexWrap: "wrap" }} data-testid="subregion-zone-tabs">
                      <button
                        type="button"
                        className={`btn sm${activeZone === "all" ? " primary" : " ghost"}`}
                        onClick={() => setActiveZone("all")}
                      >
                        {t("singleArea.allZones", { count: allSubregions.length })}
                      </button>
                      {subregionsTaxonomy.zones.map((z) => (
                        <button
                          key={z.key}
                          type="button"
                          data-testid={`zone-tab-${z.key}`}
                          className={`btn sm${activeZone === z.key ? " primary" : " ghost"}`}
                          onClick={() => setActiveZone(z.key)}
                        >
                          {getZoneLabel(z)} ({(subregionsTaxonomy.by_zone[z.key] ?? []).length})
                        </button>
                      ))}
                    </div>
                  )}
                  <div className="tool-center-chip-grid" data-testid="single-area-parts-grid">
                    {filteredParts.map((part) => {
                      const active = part.key in selectedParts;
                      const aiEvidence = aiRecommendedKeys[part.key];
                      return (
                        <button
                          key={part.key}
                          type="button"
                          className={`tool-center-chip${active ? " active" : ""}`}
                          title={`${part.hint}${part.boundary_anchor ? `\n${t("singleArea.boundaryLabel")}: ${part.boundary_anchor}` : ""}${part.forbidden_drift ? `\n${t("singleArea.forbiddenLabel")}: ${part.forbidden_drift}` : ""}`}
                          data-testid={`part-chip-${part.key}`}
                          onClick={() => togglePart(part.key)}
                        >
                          {getPartLabel(part)}
                          {aiEvidence ? ` · ${t("singleArea.aiPicked")}` : ""}
                        </button>
                      );
                    })}
                  </div>
                </div>

                {selectedPartKeys.length > 0 && (
                  <div style={{ display: "grid", gap: 8 }}>
                    <span style={{ fontWeight: 600, fontSize: 12 }}>{t("singleArea.selectedNotes")}</span>
                    {selectedPartKeys.map((key) => {
                      const part = allSubregions.find((p) => p.key === key);
                      if (!part) return null;
                      return (
                        <div key={key} className="tool-center-box-item">
                          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6 }}>
                            <strong style={{ fontSize: 12 }}>{getPartLabel(part)}</strong>
                            <button
                              type="button"
                              className="btn sm ghost"
                              onClick={() => togglePart(key)}
                              aria-label={getPartLabel(part)}
                            >
                              <Ico name="x" size={11} />
                            </button>
                          </div>
                          {aiRecommendedKeys[key] && (
                            <div style={{ fontSize: 11, color: "var(--cyan-ink)" }}>
                              {t("singleArea.aiPicked")}: {aiRecommendedKeys[key]}
                            </div>
                          )}
                          {(part.boundary_anchor || part.forbidden_drift) && (
                            <details style={{ fontSize: 11, color: "var(--ink-3)" }}>
                              <summary style={{ cursor: "pointer", userSelect: "none" }}>
                                {t("singleArea.guardrailSummary")}
                              </summary>
                              <div style={{ display: "grid", gap: 4, marginTop: 4, lineHeight: 1.4 }}>
                                {part.boundary_anchor && (
                                  <div>
                                    <b>{t("singleArea.boundaryLabel")}:</b> {part.boundary_anchor}
                                  </div>
                                )}
                                {part.forbidden_drift && (
                                  <div style={{ color: "var(--amber-ink)" }}>
                                    <b>{t("singleArea.forbiddenLabel")}:</b> {part.forbidden_drift}
                                  </div>
                                )}
                              </div>
                            </details>
                          )}
                          <input
                            type="text"
                            className="input"
                            value={selectedParts[key] ?? ""}
                            placeholder={part.placeholder}
                            aria-label={`${part.label} note`}
                            onChange={(e) =>
                              setSelectedParts((prev) => ({ ...prev, [key]: e.target.value }))
                            }
                          />
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>
            )}

            {/* Free Image Controls */}
            {effectiveToolKey === "free-image" && (
              <div style={{ display: "grid", gap: 12 }}>
                <label className="tool-center-field">
                  <span>{t("freeImage.promptLabel")}</span>
                  <textarea
                    rows={5}
                    value={freePrompt}
                    placeholder={t("freeImage.promptPlaceholder")}
                    data-testid="free-image-prompt"
                    onChange={(e) => setFreePrompt(e.target.value)}
                  />
                </label>
                <label style={{ display: "flex", alignItems: "flex-start", gap: 8, cursor: "pointer", fontSize: 12, lineHeight: 1.45 }}>
                  <input
                    type="checkbox"
                    checked={realSkinMode}
                    style={{ marginTop: 2 }}
                    onChange={(e) => setRealSkinMode(e.target.checked)}
                  />
                  <span>{t("freeImage.realSkinMode")}</span>
                </label>
              </div>
            )}

            {/* Second Life Controls */}
            {effectiveToolKey === "second-life" && presets && (
              <div style={{ display: "grid", gap: 10 }}>
                <div style={{ fontWeight: 600, fontSize: 12 }}>{t("secondLife.title")}</div>
                <div style={{ display: "grid", gridTemplateColumns: "repeat(2, minmax(0, 1fr))", gap: 8 }}>
                  {(
                    [
                      ["scene", sceneKey, setSceneKey],
                      ["outfit", outfitKey, setOutfitKey],
                      ["hairstyle", hairstyleKey, setHairstyleKey],
                      ["pose", poseKey, setPoseKey],
                    ] as const
                  ).map(([cat, value, setter]) => (
                    <label key={cat} className="tool-center-field">
                      <span>{t(`secondLife.${cat}` as never)}</span>
                      <select
                        className="select"
                        value={value}
                        data-testid={`second-life-${cat}`}
                        onChange={(e) => setter(e.target.value)}
                      >
                        <option value="">{t("secondLife.none")}</option>
                        {(presets.second_life[cat] ?? []).map((opt) => (
                          <option key={opt.key} value={opt.key}>{opt.label}</option>
                        ))}
                      </select>
                    </label>
                  ))}
                </div>
                <div style={{ display: "grid", gridTemplateColumns: "repeat(2, minmax(0, 1fr))", gap: 8 }}>
                  <input type="text" className="input" value={styleMode} placeholder={t("secondLife.styleMode")} onChange={(e) => setStyleMode(e.target.value)} />
                  <input type="text" className="input" value={angleText} placeholder={t("secondLife.angle")} onChange={(e) => setAngleText(e.target.value)} />
                  <input type="text" className="input" value={shotText} placeholder={t("secondLife.shot")} onChange={(e) => setShotText(e.target.value)} />
                  <input type="text" className="input" value={bystanders} placeholder={t("secondLife.bystanders")} onChange={(e) => setBystanders(e.target.value)} />
                </div>
              </div>
            )}

            {/* PreVSim Stage-Isolated Controls */}
            {effectiveToolKey === "prevsim" && presets && (
              <div style={{ display: "grid", gap: 10 }}>
                <label className="tool-center-field">
                  <span>{t("prevsim.project")}</span>
                  <input
                    type="text"
                    className="input"
                    value={prevsimProject}
                    placeholder={t("prevsim.projectPlaceholder")}
                    onChange={(e) => setPrevsimProject(e.target.value)}
                  />
                </label>
                <label className="tool-center-field">
                  <span>{t("prevsim.improvement")}</span>
                  <select className="select" value={prevsimImprovement} onChange={(e) => setPrevsimImprovement(e.target.value)}>
                    {presets.prevsim.improvement_levels.map((lvl) => (
                      <option key={lvl.key} value={lvl.key}>
                        {t(`prevsim.improvementLabels.${lvl.key}` as never, { defaultValue: lvl.label })}
                      </option>
                    ))}
                  </select>
                </label>

                <div style={{ display: "grid", gap: 6 }}>
                  <span style={{ fontWeight: 600, fontSize: 12 }}>{t("prevsim.stages")}</span>
                  <div style={{ display: "flex", gap: 12, flexWrap: "wrap", fontSize: 12 }}>
                    {presets.prevsim.stages.map((st) => (
                      <label key={st.key} style={{ display: "flex", alignItems: "center", gap: 5, cursor: "pointer" }}>
                        <input
                          type="checkbox"
                          checked={prevsimStages.includes(st.key)}
                          onChange={() => togglePrevsimStage(st.key)}
                        />
                        <span>{t(`prevsim.stageLabels.${st.key}` as never, { defaultValue: st.label })}</span>
                      </label>
                    ))}
                  </div>
                </div>

                <label style={{ display: "flex", alignItems: "center", gap: 8, cursor: "pointer", fontSize: 12 }}>
                  <input
                    type="checkbox"
                    checked={prevsimLockFace}
                    onChange={(e) => setPrevsimLockFace(e.target.checked)}
                  />
                  <span>{t("prevsim.lockFace")}</span>
                </label>

                <label className="tool-center-field">
                  <span>{t("prevsim.beforePrompt")}</span>
                  <textarea rows={2} value={beforePrompt} placeholder={t("prevsim.beforePlaceholder")} onChange={(e) => setBeforePrompt(e.target.value)} />
                </label>
                <label className="tool-center-field">
                  <span>{t("prevsim.duringPrompt")}</span>
                  <textarea rows={2} value={duringPrompt} placeholder={t("prevsim.duringPlaceholder")} onChange={(e) => setDuringPrompt(e.target.value)} />
                </label>
                <label className="tool-center-field">
                  <span>{t("prevsim.afterPrompt")}</span>
                  <textarea rows={2} value={afterPrompt} placeholder={t("prevsim.afterPlaceholder")} onChange={(e) => setAfterPrompt(e.target.value)} />
                </label>
              </div>
            )}

            {/* AI Model Infinite Canvas (7 Image Node Modes) */}
            {effectiveToolKey === "ai-model" && presets?.ai_model && (
              <div style={{ display: "grid", gap: 10 }} data-testid="ai-model-panel">
                <div style={{ fontWeight: 600, fontSize: 12 }}>{t("aiModel.title")}</div>
                <label className="tool-center-field">
                  <span>{t("aiModel.modeLabel")}</span>
                  <select
                    className="select"
                    data-testid="ai-model-mode-select"
                    value={aiModelMode}
                    onChange={(e) => setAiModelMode(e.target.value)}
                  >
                    {presets.ai_model.modes.map((m) => (
                      <option key={m.key} value={m.key}>
                        {t(`aiModel.modes.${m.key}` as never, { defaultValue: m.label })}
                      </option>
                    ))}
                  </select>
                </label>

                {aiModelMode === "generate_model" && (
                  <>
                    <div style={{ display: "grid", gridTemplateColumns: "repeat(3, minmax(0, 1fr))", gap: 6 }}>
                      <label className="tool-center-field">
                        <span>{t("aiModel.gender")}</span>
                        <select
                          className="select"
                          value={aiModelParams.gender ?? "女"}
                          onChange={(e) => setAiModelParams((p) => ({ ...p, gender: e.target.value }))}
                        >
                          {presets.ai_model.genders.map((g) => <option key={g} value={g}>{g}</option>)}
                        </select>
                      </label>
                      <label className="tool-center-field">
                        <span>{t("aiModel.age")}</span>
                        <select
                          className="select"
                          value={aiModelParams.age ?? "25-30岁"}
                          onChange={(e) => setAiModelParams((p) => ({ ...p, age: e.target.value }))}
                        >
                          {presets.ai_model.ages.map((a) => <option key={a} value={a}>{a}</option>)}
                        </select>
                      </label>
                      <label className="tool-center-field">
                        <span>{t("aiModel.bodyType")}</span>
                        <select
                          className="select"
                          value={aiModelParams.body_type ?? "匀称"}
                          onChange={(e) => setAiModelParams((p) => ({ ...p, body_type: e.target.value }))}
                        >
                          {presets.ai_model.body_types.map((b) => <option key={b} value={b}>{b}</option>)}
                        </select>
                      </label>
                    </div>
                    <label className="tool-center-field">
                      <span>{t("aiModel.imageReq")}</span>
                      <input
                        type="text"
                        className="input"
                        value={aiModelParams.image_req ?? ""}
                        placeholder={presets.ai_model.default_image_req}
                        onChange={(e) => setAiModelParams((p) => ({ ...p, image_req: e.target.value }))}
                      />
                    </label>
                  </>
                )}

                {aiModelMode === "lifestyle_scene" && (
                  <label className="tool-center-field">
                    <span>{t("aiModel.sceneReq")}</span>
                    <textarea
                      rows={3}
                      value={aiModelParams.scene_req ?? ""}
                      placeholder={t("aiModel.scenePlaceholder")}
                      onChange={(e) => setAiModelParams((p) => ({ ...p, scene_req: e.target.value }))}
                    />
                  </label>
                )}

                {(aiModelMode === "ugly_sim" ||
                  aiModelMode === "beauty_sim" ||
                  aiModelMode === "recovery_sim" ||
                  aiModelMode === "clinic_photo") && (
                  <>
                    <div style={{ display: "grid", gridTemplateColumns: "repeat(2, minmax(0, 1fr))", gap: 8 }}>
                      <label className="tool-center-field">
                        <span>{t("aiModel.part")}</span>
                        <input
                          type="text"
                          className="input"
                          value={aiModelParams.part ?? ""}
                          placeholder={t("aiModel.partPlaceholder")}
                          onChange={(e) => setAiModelParams((p) => ({ ...p, part: e.target.value }))}
                        />
                      </label>
                      <label className="tool-center-field">
                        <span>{t("aiModel.changeLevel")}</span>
                        <select
                          className="select"
                          value={aiModelParams.change_level ?? "自然"}
                          onChange={(e) => setAiModelParams((p) => ({ ...p, change_level: e.target.value }))}
                        >
                          {presets.ai_model.change_levels.map((lvl) => <option key={lvl} value={lvl}>{lvl}</option>)}
                        </select>
                      </label>
                    </div>
                    <label className="tool-center-field">
                      <span>{t("aiModel.requirement")}</span>
                      <textarea
                        rows={2}
                        value={aiModelParams.requirement ?? ""}
                        placeholder={t("aiModel.requirementPlaceholder")}
                        onChange={(e) => setAiModelParams((p) => ({ ...p, requirement: e.target.value }))}
                      />
                    </label>
                  </>
                )}

                {aiModelMode === "group_photo" && (
                  <div style={{ display: "grid", gap: 8 }} data-testid="ai-model-group-photo-fields">
                    <div style={{ display: "grid", gridTemplateColumns: "repeat(2, minmax(0, 1fr))", gap: 8 }}>
                      <label className="tool-center-field">
                        <span>{t("aiModel.personAPosition")}</span>
                        <select
                          className="select"
                          value={aiModelParams.person_a_position ?? "左侧"}
                          onChange={(e) => setAiModelParams((p) => ({ ...p, person_a_position: e.target.value }))}
                        >
                          {presets.ai_model.positions.map((pos) => <option key={pos} value={pos}>{pos}</option>)}
                        </select>
                      </label>
                      <label className="tool-center-field">
                        <span>{t("aiModel.personAGesture")}</span>
                        <select
                          className="select"
                          value={aiModelParams.person_a_gesture ?? "自然微笑"}
                          onChange={(e) => setAiModelParams((p) => ({ ...p, person_a_gesture: e.target.value }))}
                        >
                          {presets.ai_model.gestures.map((g) => <option key={g} value={g}>{g}</option>)}
                        </select>
                      </label>
                      <label className="tool-center-field">
                        <span>{t("aiModel.personBPosition")}</span>
                        <select
                          className="select"
                          value={aiModelParams.person_b_position ?? "右侧"}
                          onChange={(e) => setAiModelParams((p) => ({ ...p, person_b_position: e.target.value }))}
                        >
                          {presets.ai_model.positions.map((pos) => <option key={pos} value={pos}>{pos}</option>)}
                        </select>
                      </label>
                      <label className="tool-center-field">
                        <span>{t("aiModel.personBGesture")}</span>
                        <select
                          className="select"
                          value={aiModelParams.person_b_gesture ?? "自然微笑"}
                          onChange={(e) => setAiModelParams((p) => ({ ...p, person_b_gesture: e.target.value }))}
                        >
                          {presets.ai_model.gestures.map((g) => <option key={g} value={g}>{g}</option>)}
                        </select>
                      </label>
                    </div>
                    <label className="tool-center-field">
                      <span>{t("aiModel.groupDesc")}</span>
                      <textarea
                        rows={2}
                        value={aiModelParams.description ?? ""}
                        placeholder={t("aiModel.groupDescPlaceholder")}
                        onChange={(e) => setAiModelParams((p) => ({ ...p, description: e.target.value }))}
                      />
                    </label>
                  </div>
                )}

                <label className="tool-center-field">
                  <span>{t("aiModel.refNote")}</span>
                  <input
                    type="text"
                    className="input"
                    value={aiModelParams.ref_note ?? ""}
                    placeholder={t("aiModel.refNotePlaceholder")}
                    onChange={(e) => setAiModelParams((p) => ({ ...p, ref_note: e.target.value }))}
                  />
                </label>
              </div>
            )}

            {/* Isolated Video Lab Controls (/api/video-runs) */}
            {isVideoTool && videoCatalogQuery.data && (
              <div style={{ display: "grid", gap: 10 }} data-testid="video-controls-panel">
                <span className="badge" style={{ justifySelf: "start" }}>{t("video.badgeIsolated")}</span>

                {effectiveToolKey === "micro-motion" && (
                  <div style={{ display: "grid", gap: 6 }}>
                    <span style={{ fontWeight: 600, fontSize: 12 }}>{t("video.microPresetsTitle")}</span>
                    <div className="tool-center-chip-grid" data-testid="micro-motion-presets">
                      {videoCatalogQuery.data.presets.micro_motion.map((p) => (
                        <button
                          key={p.key}
                          type="button"
                          className={`tool-center-chip${videoMotionPreset === p.key ? " active" : ""}`}
                          title={p.prompt}
                          onClick={() => setVideoMotionPreset(p.key)}
                        >
                          {p.label}
                        </button>
                      ))}
                    </div>
                  </div>
                )}

                <label className="tool-center-field">
                  <span>{t("video.promptLabel")}</span>
                  <textarea
                    rows={3}
                    value={videoPrompt}
                    data-testid="video-prompt-input"
                    placeholder={t("video.promptPlaceholder")}
                    onChange={(e) => setVideoPrompt(e.target.value)}
                  />
                </label>

                <label className="tool-center-field">
                  <span>{t("video.negativePromptLabel")}</span>
                  <input
                    type="text"
                    className="input"
                    value={videoNegativePrompt}
                    onChange={(e) => setVideoNegativePrompt(e.target.value)}
                  />
                </label>

                <label className="tool-center-field">
                  <span>{t("video.providerModeLabel")}</span>
                  <select
                    className="select"
                    data-testid="video-provider-select"
                    value={videoProvider}
                    onChange={(e) => {
                      const val = e.target.value;
                      setVideoProvider(
                        val === "direct_tuzi_videos" ||
                          val === "google_ai_studio_web" ||
                          val === "google_flow_web"
                          ? val
                          : "google_flow_auto"
                      );
                    }}
                  >
                    <option value="google_flow_auto">{t("video.modeFlowAuto")}</option>
                    <option value="google_flow_web">{t("video.modeFlowWeb")}</option>
                    <option value="google_ai_studio_web">{t("video.modeAiStudioWeb")}</option>
                    <option value="direct_tuzi_videos">{t("video.modeTuziApi")}</option>
                  </select>
                </label>

                {isWebHandoffProvider(videoProvider) ? (
                  <div className="studio-role-notice" data-testid="video-web-mode-notice">
                    <Ico name="sparkles" size={13} />
                    <span>
                      {effectiveToolKey === "motion-mimic" && videoProvider === "google_flow_auto"
                        ? t("video.flowAutoMimicHint")
                        : videoProvider === "google_flow_auto"
                          ? t("video.flowAutoReadyNotice")
                          : videoProvider === "google_flow_web"
                            ? t("video.flowWebReadyNotice")
                            : t("video.webReadyNotice")}
                    </span>
                  </div>
                ) : (
                  <label className="tool-center-field">
                    <span>{t("video.modelLabel")}</span>
                    <select
                      className="select"
                      data-testid="video-model-select"
                      value={videoModel}
                      onChange={(e) => setVideoModel(e.target.value)}
                    >
                      <option value="">
                        {videoCatalogQuery.data.providers.direct_tuzi_videos?.model || "veo3-fast"} (default)
                      </option>
                      {(videoCatalogQuery.data.providers.direct_tuzi_videos?.recommended_models ?? []).map((m) => (
                        <option key={m} value={m}>{m}</option>
                      ))}
                    </select>
                  </label>
                )}

                <div style={{ display: "grid", gridTemplateColumns: "repeat(3, minmax(0, 1fr))", gap: 6 }}>
                  <label className="tool-center-field">
                    <span>{t("video.durationLabel")}</span>
                    <select
                      className="select"
                      value={String(videoDuration)}
                      onChange={(e) => setVideoDuration(Number(e.target.value))}
                    >
                      {videoCatalogQuery.data.presets.durations.map((d) => (
                        <option key={d} value={String(d)}>{d}s</option>
                      ))}
                    </select>
                  </label>
                  <label className="tool-center-field">
                    <span>{t("video.aspectLabel")}</span>
                    <select
                      className="select"
                      value={videoAspectRatio}
                      onChange={(e) => setVideoAspectRatio(e.target.value as "9:16" | "16:9" | "1:1")}
                    >
                      {videoCatalogQuery.data.presets.aspect_ratios.map((ar) => (
                        <option key={ar} value={ar}>{ar}</option>
                      ))}
                    </select>
                  </label>
                  <label className="tool-center-field">
                    <span>{t("video.resolutionLabel")}</span>
                    <select
                      className="select"
                      value={videoResolution}
                      onChange={(e) => setVideoResolution(e.target.value as "720p" | "1080p")}
                    >
                      {videoCatalogQuery.data.presets.resolutions.map((res) => (
                        <option key={res} value={res}>{res}</option>
                      ))}
                    </select>
                  </label>
                </div>
              </div>
            )}

            {/* Optional Face Stickers Picker */}
            {presets && (effectiveToolKey === "single-area-adjustment" || effectiveToolKey === "free-image" || effectiveToolKey === "second-life" || effectiveToolKey === "ai-model") && (
              <details className="tool-center-details">
                <summary>
                  {t("stickers.title")}
                  {selectedStickers.length > 0 && ` · ${t("stickers.selected", { count: selectedStickers.length })}`}
                </summary>
                <div style={{ display: "grid", gap: 8, marginTop: 10 }}>
                  <div style={{ display: "flex", gap: 5, flexWrap: "wrap" }}>
                    {Object.keys(presets.stickers_by_category).map((cat) => (
                      <button
                        key={cat}
                        type="button"
                        className={`btn sm${activeStickerCat === cat ? " cyan" : ""}`}
                        onClick={() => setActiveStickerCat(cat)}
                      >
                        {t(`stickers.categories.${cat}` as never, { defaultValue: cat })}
                      </button>
                    ))}
                  </div>
                  <div className="tool-center-chip-grid">
                    {(presets.stickers_by_category[activeStickerCat] ?? []).map((st) => {
                      const active = selectedStickers.includes(st.key);
                      return (
                        <button
                          key={st.key}
                          type="button"
                          className={`tool-center-chip${active ? " active" : ""}`}
                          title={`${st.description}\n${st.prompt}`}
                          onClick={() => toggleSticker(st.key)}
                        >
                          {st.label}
                        </button>
                      );
                    })}
                  </div>
                </div>
              </details>
            )}

            {/* Healvision Focus Targets */}
            {effectiveToolKey === "healvision" && (
              <label className="tool-center-field">
                <span>{t("common.focusTargets")}</span>
                <input
                  type="text"
                  className="input"
                  value={focusTargetsText}
                  placeholder={t("common.focusTargetsPlaceholder")}
                  onChange={(e) => setFocusTargetsText(e.target.value)}
                />
              </label>
            )}

            {/* Per-tool Image Model Selector */}
            {!isVideoTool && (() => {
              const defaultImageModel =
                providers[activeTool?.provider ?? ""]?.model || "gpt-image-2.6-flare";
              const liveModels = upstreamModelsQuery.data?.live_image_models ?? [];
              const liveSet = new Set(liveModels);
              const rawCurated =
                upstreamModelsQuery.data?.curated_models ??
                providers[activeTool?.provider ?? ""]?.recommended_models ??
                [];
              const curatedModels = rawCurated.filter((m) => !liveSet.has(m));
              const selectedToolModel = imageModelsByTool[effectiveToolKey] ?? "";
              const hasExtraSelectedModel = Boolean(
                selectedToolModel && !liveSet.has(selectedToolModel) && !curatedModels.includes(selectedToolModel)
              );
              const modelStatus = upstreamModelsQuery.data;
              return (
                <div className="tool-center-field">
                  <div className="studio-model-row">
                    <span style={{ fontWeight: 600 }}>{t("common.imageModelLabel")}</span>
                    <button
                      type="button"
                      className="btn sm ghost"
                      data-testid="refresh-image-models-btn"
                      disabled={isRefreshingModels}
                      onClick={() => void handleRefreshUpstreamModels()}
                    >
                      <Ico name="refresh" size={11} />
                      <span>
                        {isRefreshingModels ? t("common.refreshingModels") : t("common.refreshModels")}
                      </span>
                    </button>
                  </div>
                  <select
                    className="select"
                    data-testid="image-model-select"
                    value={selectedToolModel}
                    onChange={(e) =>
                      setImageModelsByTool((prev) => ({
                        ...prev,
                        [effectiveToolKey]: e.target.value,
                      }))
                    }
                  >
                    <option value="">
                      {defaultImageModel} ({t("common.defaultSuffix")})
                    </option>
                    {hasExtraSelectedModel && (
                      <option value={selectedToolModel}>{selectedToolModel}</option>
                    )}
                    {liveModels.length > 0 && (
                      <optgroup label={t("common.liveModelsGroup")}>
                        {liveModels.map((m) => (
                          <option key={`live-${m}`} value={m}>
                            {m}
                          </option>
                        ))}
                      </optgroup>
                    )}
                    {curatedModels.length > 0 && (
                      <optgroup label={t("common.curatedModelsGroup")}>
                        {curatedModels.map((m) => (
                          <option key={`curated-${m}`} value={m}>
                            {m}
                          </option>
                        ))}
                      </optgroup>
                    )}
                  </select>
                  {modelStatus && (
                    <span style={{ fontSize: 11, color: "var(--ink-3)", lineHeight: 1.35 }}>
                      {modelStatus.source === "upstream_live"
                        ? t("common.liveModelsCount", { count: liveModels.length })
                        : t("common.curatedOnlyHint", {
                            reason: modelStatus.error || "offline",
                          })}
                    </span>
                  )}
                </div>
              );
            })()}

            {/* Global Note */}
            <label className="tool-center-field">
              <span>{t("common.globalNote")}</span>
              <textarea
                rows={2}
                value={globalNote}
                placeholder={t("common.globalNotePlaceholder")}
                onChange={(e) => setGlobalNote(e.target.value)}
              />
            </label>

            {/* Collapsed Advanced Options */}
            {!isVideoTool && (
              <details className="tool-center-details" data-testid="tool-advanced-options">
              <summary>{t("common.advancedOptions")}</summary>
              <div style={{ display: "grid", gap: 10, marginTop: 10 }}>
                {effectiveToolKey === "ai-retouch" && (
                  <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    <label className="btn sm ghost">
                      <Ico name="plus" size={11} />
                      <span>{t("upload.maskImage")}</span>
                      <input
                        type="file"
                        accept="image/png,.png"
                        style={{ display: "none" }}
                        onChange={(e) => {
                          void handleUploadSingle(e.target.files?.[0] ?? null, setMaskImage);
                          e.target.value = "";
                        }}
                      />
                    </label>
                    {maskImage && (
                      <>
                        <span className="meta">{maskImage.name}</span>
                        <button type="button" className="btn sm ghost" onClick={() => setMaskImage(null)}>
                          {t("upload.clear")}
                        </button>
                      </>
                    )}
                  </div>
                )}

                {effectiveToolKey !== "free-image" && effectiveToolKey !== "prevsim" && (
                  <label className="tool-center-field">
                    <span>{t("common.promptOverride")}</span>
                    <textarea
                      rows={3}
                      value={promptOverride}
                      placeholder={t("common.promptOverridePlaceholder")}
                      onChange={(e) => setPromptOverride(e.target.value)}
                    />
                  </label>
                )}

                <label className="tool-center-field">
                  <span>{t("common.customModelOverride")}</span>
                  <input
                    type="text"
                    className="input"
                    value={customModelByTool[effectiveToolKey] ?? ""}
                    placeholder={providers[activeTool?.provider ?? ""]?.model || "gpt-image-2.6-flare"}
                    onChange={(e) =>
                      setCustomModelByTool((prev) => ({
                        ...prev,
                        [effectiveToolKey]: e.target.value,
                      }))
                    }
                  />
                </label>
              </div>
            </details>
            )}

            {formError && (
              <div
                role="alert"
                style={{
                  padding: "8px 10px",
                  borderRadius: 7,
                  background: "var(--err-50)",
                  border: "1px solid var(--err-100)",
                  color: "var(--err)",
                  fontSize: 12,
                }}
              >
                {formError}
              </div>
            )}
          </div>

          <div className="studio-inspector-footer" data-testid="tool-sticky-submit">
            <div className="studio-inspector-summary">
              {isVideoTool
                ? `${t(`catalog.${effectiveToolKey}.short` as never, { defaultValue: effectiveToolKey })} · ${videoDuration}s · ${videoAspectRatio}`
                : effectiveToolKey === "single-area-adjustment"
                  ? t("common.stickyReady", {
                      parts: selectedPartKeys.length,
                      boxes: focusRegions.length,
                      strength: strengthLabel,
                    })
                  : t("common.stickyReadySimple", {
                      tool: activeTool ? getToolName(activeTool) : effectiveToolKey,
                    })}
            </div>
            <button
              type="button"
              className="ll-step-cta"
              data-testid="tool-submit-btn"
              disabled={isVideoTool ? videoRunMutation.isPending : runMutation.isPending}
              onClick={handleSubmit}
            >
              <span className="ll-step-cta-main">
                <span className="ll-step-cta-text">
                  <strong>
                    {isVideoTool
                      ? videoRunMutation.isPending
                        ? t("video.submitting")
                        : videoProvider === "google_flow_auto"
                          ? t("video.submitFlowAuto")
                          : videoProvider === "google_flow_web"
                            ? t("video.submitFlowWebHandoff")
                            : videoProvider === "google_ai_studio_web"
                              ? t("video.submitWebHandoff")
                              : t("video.submit")
                      : runMutation.isPending
                        ? t("common.submitting")
                        : t("common.submit")}
                  </strong>
                  <small>
                    {isVideoTool
                      ? videoProvider === "google_flow_auto"
                        ? "FLOW AUTO"
                        : videoProvider === "google_flow_web"
                          ? "GOOGLE FLOW"
                          : videoProvider === "google_ai_studio_web"
                            ? "AI STUDIO"
                            : "VIDEO GEN"
                      : "GENERATE"}
                  </small>
                </span>
                <span className="ll-step-cta-arrow">→</span>
              </span>
            </button>
          </div>
        </aside>
      </div>
    </div>
  );
}

function ResultAuditCard({
  run,
  cancelling,
  retrying,
  onCancel,
  onRetry,
  onHandoffToPreview,
  onInspectSourceToolRun,
}: {
  run: ToolRunRecord;
  cancelling: boolean;
  retrying: boolean;
  onCancel: (id: number) => void;
  onRetry: (id: number) => void;
  onHandoffToPreview: (run: ToolRunRecord, targetTool: "second-life" | "micro-motion") => void;
  onInspectSourceToolRun: (runId: number, sourceTool?: string) => void;
}) {
  const { t } = useTranslation("toolCenter");

  const tone = statusBadgeStyle(run.status);
  const imageKinds = [
    "prevsim_before",
    "prevsim_during",
    "prevsim_after",
    "original_after",
    "before_reference",
    "ai_after_simulation",
    "difference_heatmap",
    "prevsim_before_heatmap",
    "prevsim_during_heatmap",
    "prevsim_after_heatmap",
  ];
  const refByKind = new Map(run.output_refs.map((ref) => [ref.kind, ref]));
  const compareBeforeRef = refByKind.get("prevsim_before") ?? refByKind.get("original_after") ?? null;
  const compareAfterRef = refByKind.get("prevsim_after") ?? refByKind.get("ai_after_simulation") ?? null;
  const hasComparePair = Boolean(compareBeforeRef && compareAfterRef);
  const compareExcludedKinds = hasComparePair
    ? new Set([compareBeforeRef!.kind, compareAfterRef!.kind])
    : new Set<string>();
  const visibleImages = imageKinds
    .filter((kind) => refByKind.has(kind) && !compareExcludedKinds.has(kind))
    .map((kind) => ({
      kind,
      label: t(`result.fileLabels.${kind}` as never, { defaultValue: kind }),
      url: refByKind.get(kind)?.url || toolRunFileUrl(run.id, kind),
    }));

  const audit = run.audit ?? {};
  const handoffKind = pickHandoffOutputKind(run);
  const lineage = readHandoffLineage(audit);
  const stagesMap = (audit.stages ?? null) as Record<string, Record<string, unknown>> | null;
  const primaryStageKey = typeof audit.primary_stage === "string" ? audit.primary_stage : "";
  const diff = (
    audit.difference_analysis ??
    (stagesMap && primaryStageKey ? stagesMap[primaryStageKey]?.difference_analysis : null) ??
    null
  ) as Record<string, unknown> | null;
  const diffSkipped = Boolean(diff && diff.skipped);
  const fullScore = asNumber(diff?.full_frame_change_score) ?? asNumber(diff?.mean_rgb_delta);
  const targetScore = asNumber(diff?.target_region_change_score) ?? asNumber(diff?.focus_mean_delta);
  const outsideScore = asNumber(diff?.non_target_change_score) ?? asNumber(diff?.outside_focus_mean_delta);
  const changedRatio = asNumber(diff?.changed_pixel_ratio_8pct) ?? asNumber(diff?.changed_pixel_ratio);
  const promptText = typeof audit.prompt === "string" ? audit.prompt : "";
  const stageIsolation = Boolean(audit.stage_isolation);
  const parallelStages = Boolean(audit.parallel_stages);
  const fallbackUsed = Boolean(audit.fallback_used);
  const durationMs = asNumber(audit.duration_ms) ?? asNumber(run.progress?.elapsed_ms);
  const attemptCount = asNumber(audit.attempt_count);
  const errorCategory = typeof audit.error_category === "string" ? audit.error_category : "";

  const active = isActiveStatus(run.status);
  const progress = run.progress ?? (audit.progress as ToolRunRecord["progress"] | undefined);
  const doneStages = progress?.completed_stages ?? 0;
  const totalStages = Math.max(1, progress?.total_stages ?? 1);
  const progressPct = active
    ? Math.max(8, Math.round((doneStages / totalStages) * 100))
    : run.status === "done"
      ? 100
      : Math.round((doneStages / totalStages) * 100);
  const stageStates = progress?.stage_states ?? {};
  const stageEntries = Object.entries(stageStates);

  const canCancel = run.status === "queued";
  const canRetry = run.status === "failed" || run.status === "cancelled" || run.status === "done_with_issues";

  return (
    <section className="card" data-testid="tool-result-card">
      <div className="card-h">
        <div className="t">
          <Ico name="eye" size={13} />
          <span>{t("result.title")} · #{run.id}</span>
        </div>
        <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
          {canCancel && (
            <button
              type="button"
              className="btn sm danger"
              data-testid="tool-cancel-btn"
              disabled={cancelling}
              onClick={() => onCancel(run.id)}
            >
              {cancelling ? t("result.cancelling") : t("result.cancel")}
            </button>
          )}
          {canRetry && (
            <button
              type="button"
              className="btn sm cyan"
              data-testid="tool-retry-btn"
              disabled={retrying}
              onClick={() => onRetry(run.id)}
            >
              {retrying ? t("result.retrying") : t("result.retry")}
            </button>
          )}
          <span
            className="badge"
            data-status={run.status}
            style={{ background: tone.bg, color: tone.color, borderColor: tone.border }}
          >
            {t(`result.status.${run.status}` as never, { defaultValue: run.status })}
          </span>
        </div>
      </div>

      <div className="card-b" style={{ display: "grid", gap: 14 }}>
        {(active || stageEntries.length > 1) && (
          <div className="tool-center-progress-box" data-testid="tool-progress-box">
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, fontSize: 12 }}>
              <strong style={{ color: "var(--cyan-ink)" }}>
                {active ? t("result.pollingActive") : t("result.progress")}
              </strong>
              <span style={{ fontFamily: "var(--mono)", fontSize: 11.5, color: "var(--cyan-ink)" }}>
                {t("result.stageProgress", { done: doneStages, total: totalStages })}
              </span>
            </div>
            <div className="tool-center-progress-bar">
              <i style={{ width: `${Math.min(100, Math.max(0, progressPct))}%` }} />
            </div>
            {stageEntries.length > 0 && (
              <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                {stageEntries.map(([st, state]) => {
                  const stTone = statusBadgeStyle(state);
                  return (
                    <span
                      key={st}
                      className="badge"
                      style={{ background: stTone.bg, color: stTone.color, borderColor: stTone.border }}
                    >
                      {st}: {state}
                    </span>
                  );
                })}
              </div>
            )}
          </div>
        )}

        <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
          <span className="badge" style={{ background: "var(--amber-50)", color: "var(--amber-ink)", borderColor: "var(--amber-200)" }}>
            {t("result.cannotPublish")}
          </span>
          {stageIsolation && (
            <span className="badge" style={{ background: "var(--cyan-50)", color: "var(--cyan-ink)", borderColor: "var(--cyan-200)" }}>
              {t("result.stageIsolation")}
            </span>
          )}
          {parallelStages && (
            <span className="badge" style={{ background: "var(--cyan-50)", color: "var(--cyan-ink)", borderColor: "var(--cyan-200)" }}>
              {t("result.parallelStages")}
            </span>
          )}
          {fallbackUsed && (
            <span className="badge" style={{ background: "var(--amber-50)", color: "var(--amber-ink)", borderColor: "var(--amber-200)" }}>
              {t("result.fallbackUsed")}
            </span>
          )}
          {errorCategory && (
            <span className="badge" style={{ background: "var(--err-50)", color: "var(--err)", borderColor: "var(--err-100)" }}>
              {t("result.errorCategory")}: {errorCategory}
            </span>
          )}
          <span style={{ fontSize: 11, color: "var(--ink-4)", fontFamily: "var(--mono)", marginLeft: "auto" }}>
            {[
              durationMs !== null && durationMs > 0 ? t("result.duration", { sec: (durationMs / 1000).toFixed(1) }) : null,
              attemptCount !== null && attemptCount > 1 ? t("result.attempts", { count: attemptCount }) : null,
              run.model_name || null,
            ]
              .filter(Boolean)
              .join(" · ")}
          </span>
        </div>

        {STEP1_CLINICAL_TOOLS.has(run.tool) && (
          <div className="studio-step-note" data-testid="step1-controlled-note">
            <Ico name="sparkles" size={13} />
            <span>{t("handoff.step1Note")}</span>
          </div>
        )}

        {lineage && (
          <div className="studio-lineage-banner" data-testid="step2-result-lineage">
            <span>
              {t("handoff.resultLineage", {
                id: lineage.source_run_id,
                targets: formatTargetsSuffix(lineage.source_targets),
              })}
            </span>
            <button
              type="button"
              className="btn sm ghost"
              data-testid="jump-to-source-run"
              onClick={() => onInspectSourceToolRun(lineage.source_run_id, lineage.source_tool)}
            >
              {t("handoff.backToStep1", { id: lineage.source_run_id })}
            </button>
          </div>
        )}

        {run.error_message && (
          <div
            role="alert"
            style={{
              padding: "8px 10px",
              borderRadius: 7,
              background: "var(--err-50)",
              border: "1px solid var(--err-100)",
              color: "var(--err)",
              fontSize: 12,
              whiteSpace: "pre-wrap",
            }}
          >
            {run.error_message}
          </div>
        )}

        {hasComparePair && compareBeforeRef && compareAfterRef && (
          <BeforeAfterCompare
            beforeUrl={compareBeforeRef.url || toolRunFileUrl(run.id, compareBeforeRef.kind)}
            afterUrl={compareAfterRef.url || toolRunFileUrl(run.id, compareAfterRef.kind)}
            beforeLabel={t(`result.fileLabels.${compareBeforeRef.kind}` as never, { defaultValue: compareBeforeRef.kind })}
            afterLabel={t(`result.fileLabels.${compareAfterRef.kind}` as never, { defaultValue: compareAfterRef.kind })}
            downloadFilename={`tool-run-${run.id}-${compareAfterRef.kind}.jpg`}
            labels={{
              sliderMode: t("result.compare.sliderMode"),
              sideBySideMode: t("result.compare.sideBySideMode"),
              zoom: t("result.compare.zoom"),
              download: t("result.compare.download"),
              close: t("result.compare.close"),
              resetZoom: t("result.compare.resetZoom"),
              sliderAria: t("result.compare.sliderAria"),
            }}
          />
        )}

        {handoffKind && (STEP1_CLINICAL_TOOLS.has(run.tool) || run.tool === "second-life") && (
          <div className="studio-handoff-bar" data-testid="step2-handoff-bar">
            <div className="studio-handoff-copy">
              <strong>{t("handoff.step2Title")}</strong>
              <span>{t("handoff.step2Desc")}</span>
            </div>
            <div className="studio-handoff-actions">
              {run.tool !== "second-life" && (
                <button
                  type="button"
                  className="btn sm primary"
                  data-testid="handoff-to-second-life"
                  onClick={() => onHandoffToPreview(run, "second-life")}
                >
                  {t("handoff.toSecondLife")}
                </button>
              )}
              <button
                type="button"
                className="btn sm cyan"
                data-testid="handoff-to-micro-motion"
                onClick={() => onHandoffToPreview(run, "micro-motion")}
              >
                {t("handoff.toMicroMotion")}
              </button>
            </div>
          </div>
        )}

        {visibleImages.length === 1 && diff && !diffSkipped ? (
          <div className="studio-result-audit-split">
            <div data-testid="tool-secondary-gallery">
              {visibleImages.map((item) => (
                <a
                  key={item.kind}
                  href={item.url}
                  target="_blank"
                  rel="noreferrer"
                  className="tool-center-output-tile"
                >
                  <span className="tool-center-output-img">
                    <img src={item.url} alt={item.label} loading="lazy" />
                  </span>
                  <span className="tool-center-output-label">{item.label}</span>
                </a>
              ))}
            </div>
            <div style={{ display: "grid", gap: 8, alignContent: "start" }}>
              <span style={{ fontWeight: 600, fontSize: 12 }}>{t("result.diffMetrics")}</span>
              <div className="tool-center-metrics-grid compact" data-testid="tool-diff-metrics">
                <div className="tool-center-metric">
                  <span>{t("result.meanDelta")}</span>
                  <strong>{formatNum(fullScore)}</strong>
                </div>
                <div className="tool-center-metric">
                  <span>{t("result.focusDelta")}</span>
                  <strong>{formatNum(targetScore)}</strong>
                </div>
                <div className="tool-center-metric">
                  <span>{t("result.outsideDelta")}</span>
                  <strong>{formatNum(outsideScore)}</strong>
                </div>
                <div className="tool-center-metric">
                  <span>{t("result.changedPct")}</span>
                  <strong>{formatPct(changedRatio)}</strong>
                </div>
              </div>
            </div>
          </div>
        ) : (
          <>
            {visibleImages.length > 0 && (
              <div className="tool-center-output-grid" data-testid="tool-secondary-gallery">
                {visibleImages.map((item) => (
                  <a
                    key={item.kind}
                    href={item.url}
                    target="_blank"
                    rel="noreferrer"
                    className="tool-center-output-tile"
                  >
                    <span className="tool-center-output-img">
                      <img src={item.url} alt={item.label} loading="lazy" />
                    </span>
                    <span className="tool-center-output-label">{item.label}</span>
                  </a>
                ))}
              </div>
            )}

            {diff && (
              <div style={{ display: "grid", gap: 6 }}>
                <span style={{ fontWeight: 600, fontSize: 12 }}>{t("result.diffMetrics")}</span>
                {diffSkipped ? (
                  <div style={{ fontSize: 12, color: "var(--ink-3)" }}>{t("result.diffSkipped")}</div>
                ) : (
                  <div className="tool-center-metrics-grid" data-testid="tool-diff-metrics">
                    <div className="tool-center-metric">
                      <span>{t("result.meanDelta")}</span>
                      <strong>{formatNum(fullScore)}</strong>
                    </div>
                    <div className="tool-center-metric">
                      <span>{t("result.focusDelta")}</span>
                      <strong>{formatNum(targetScore)}</strong>
                    </div>
                    <div className="tool-center-metric">
                      <span>{t("result.outsideDelta")}</span>
                      <strong>{formatNum(outsideScore)}</strong>
                    </div>
                    <div className="tool-center-metric">
                      <span>{t("result.changedPct")}</span>
                      <strong>{formatPct(changedRatio)}</strong>
                    </div>
                  </div>
                )}
              </div>
            )}
          </>
        )}

        {promptText && (
          <details className="tool-center-details">
            <summary>{t("result.assembledPrompt")}</summary>
            <pre className="tool-center-pre">{promptText}</pre>
          </details>
        )}

        <details className="tool-center-details">
          <summary>{t("result.rawAudit")}</summary>
          <pre className="tool-center-pre">{JSON.stringify(audit, null, 2)}</pre>
        </details>
      </div>
    </section>
  );
}

function VideoResultCard({
  run,
  secondaryEditPresets,
  flowAutoReady,
  syncing,
  cancelling,
  attaching,
  savingUrl,
  autoEditing,
  onSync,
  onCancel,
  onAttachVideo,
  onSaveExternalUrl,
  onTriggerFlowEdit,
  onInspectSourceToolRun,
}: {
  run: VideoRunRecord;
  secondaryEditPresets: VideoMotionPreset[];
  flowAutoReady: boolean;
  syncing: boolean;
  cancelling: boolean;
  attaching: boolean;
  savingUrl: boolean;
  autoEditing: boolean;
  onSync: (id: number) => void;
  onCancel: (id: number) => void;
  onAttachVideo: (id: number, file: File) => void;
  onSaveExternalUrl: (id: number, externalUrl: string) => Promise<VideoRunRecord>;
  onTriggerFlowEdit: (id: number, presetKey: string, instruction: string) => void;
  onInspectSourceToolRun: (runId: number, sourceTool?: string) => void;
}) {
  const { t } = useTranslation("toolCenter");
  const [copiedPrompt, setCopiedPrompt] = useState(false);
  const [copiedSecondary, setCopiedSecondary] = useState(false);
  const [selectedSecondaryKey, setSelectedSecondaryKey] = useState<string>("");
  const [secondaryNote, setSecondaryNote] = useState("");
  const [urlSaved, setUrlSaved] = useState(false);
  const [draftUrlOverride, setDraftUrlOverride] = useState<string | null>(null);
  const tone = statusBadgeStyle(run.status);
  const lineage = readHandoffLineage(run.audit);
  const isFlowRun = isFlowProvider(run.provider);
  const isFlowAutoRun = run.provider === "google_flow_auto";
  const webHandoff = (
    isWebHandoffProvider(run.provider) &&
    run.audit &&
    typeof run.audit.web_handoff === "object" &&
    run.audit.web_handoff !== null
      ? (run.audit.web_handoff as {
          provider?: string;
          launch_url?: string;
          external_url?: string | null;
          copy_prompt?: string;
          negative_prompt?: string | null;
          secondary_edit_guard?: string;
          reference_download_url?: string | null;
          revision?: number;
          revisions?: { revision?: number; filename?: string; bytes?: number }[];
        })
      : null
  );
  const externalUrlDraft = draftUrlOverride ?? (webHandoff?.external_url || "");
  const savedEditUrl = webHandoff?.external_url || "";
  const canAutoSecondaryEdit =
    flowAutoReady &&
    !autoEditing &&
    !isActiveStatus(run.status) &&
    Boolean(savedEditUrl && savedEditUrl.includes("flow.google.com") && savedEditUrl.includes("/edit/")) &&
    Boolean(selectedSecondaryKey || secondaryNote.trim());

  const revisionCount = Number(
    (typeof run.audit?.video_revision === "number" ? run.audit.video_revision : webHandoff?.revision) || 0
  );
  const openStudioHref =
    webHandoff?.external_url ||
    webHandoff?.launch_url ||
    (isFlowRun ? "https://flow.google.com/" : "https://aistudio.google.com/");

  const handleCopyPrompt = async () => {
    const promptBody = webHandoff?.copy_prompt || run.prompt;
    const fullText = webHandoff?.negative_prompt
      ? `${promptBody}\n\nNegative: ${webHandoff.negative_prompt}`
      : promptBody;
    try {
      await navigator.clipboard.writeText(fullText);
    } catch {
      // Fallback ignored in restricted clipboard environments
    }
    setCopiedPrompt(true);
    window.setTimeout(() => setCopiedPrompt(false), 2000);
  };

  const handleCopySecondaryPrompt = async () => {
    const preset = secondaryEditPresets.find((p) => p.key === selectedSecondaryKey);
    const guard =
      webHandoff?.secondary_edit_guard ||
      "严格保持同一人物身份、五官比例与轮廓与原视频一致，不漂移不回弹，保留真实皮肤纹理，无文字水印。";
    const parts = [preset?.prompt, secondaryNote.trim(), guard].filter(Boolean);
    try {
      await navigator.clipboard.writeText(parts.join(" "));
    } catch {
      // Fallback ignored in restricted clipboard environments
    }
    setCopiedSecondary(true);
    window.setTimeout(() => setCopiedSecondary(false), 2000);
  };

  const handleSaveExternalUrl = async () => {
    try {
      await onSaveExternalUrl(run.id, externalUrlDraft);
      setDraftUrlOverride(null);
      setUrlSaved(true);
      window.setTimeout(() => setUrlSaved(false), 2000);
    } catch {
      // Error surfaced via parent mutation onError
    }
  };

  const videoRef = run.output_refs.find((r) => r.kind === "video");
  const videoSrc = videoRef ? videoRef.url || videoRunFileUrl(run.id, "video") : null;
  const pct = run.progress?.pct ?? (run.status === "done" ? 100 : isActiveStatus(run.status) ? 20 : 0);

  return (
    <section className="card" data-testid="video-result-card">
      <div className="card-h">
        <div className="t">
          <Ico name="eye" size={13} />
          <span>{t(`catalog.${run.tool}.name` as never, { defaultValue: run.tool })} · V#{run.id}</span>
        </div>
        <div style={{ display: "flex", gap: 6, alignItems: "center", flexWrap: "wrap" }}>
          {run.upstream_task_id && (
            <button
              type="button"
              className="btn sm"
              data-testid="video-sync-btn"
              disabled={syncing}
              onClick={() => onSync(run.id)}
            >
              {syncing ? t("video.syncing") : t("video.syncBtn")}
            </button>
          )}
          {run.status === "queued" && (
            <button
              type="button"
              className="btn sm danger"
              disabled={cancelling}
              onClick={() => onCancel(run.id)}
            >
              {t("video.cancelBtn")}
            </button>
          )}
          {revisionCount > 0 && (
            <span className="badge" data-testid="video-revision-badge">
              {t("video.revisionBadge", { rev: revisionCount })}
            </span>
          )}
          <span
            className="badge"
            data-status={run.status}
            style={{ background: tone.bg, color: tone.color, borderColor: tone.border }}
          >
            {t(`result.status.${run.status}` as never, { defaultValue: run.status })}
          </span>
        </div>
      </div>

      <div className="card-b" style={{ display: "grid", gap: 12 }}>
        <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
          <span className="badge">{t("video.badgeIsolated")}</span>
          <span className="badge">{t("result.cannotPublish")}</span>
          {run.upstream_task_id && (
            <span className="badge" style={{ fontFamily: "var(--mono)" }}>
              {t("video.taskId")}: {run.upstream_task_id}
            </span>
          )}
          <span style={{ fontSize: 11, color: "var(--ink-4)", fontFamily: "var(--mono)", marginLeft: "auto" }}>
            {[run.model_name, run.duration_sec ? `${run.duration_sec}s` : null, run.aspect_ratio, run.resolution].filter(Boolean).join(" · ")}
          </span>
        </div>

        {lineage && (
          <div className="studio-lineage-banner" data-testid="video-step2-lineage">
            <span>
              {t("handoff.videoResultLineage", {
                id: lineage.source_run_id,
                targets: formatTargetsSuffix(lineage.source_targets),
              })}
            </span>
            <button
              type="button"
              className="btn sm ghost"
              data-testid="video-jump-to-source-run"
              onClick={() => onInspectSourceToolRun(lineage.source_run_id, lineage.source_tool)}
            >
              {t("handoff.backToStep1", { id: lineage.source_run_id })}
            </button>
          </div>
        )}

        {(isActiveStatus(run.status) || run.status === "queued") && (
          <div className="tool-center-progress-box" data-testid="video-progress-box">
            <div style={{ display: "flex", justifyContent: "space-between", fontSize: 12 }}>
              <strong>{run.progress?.message || t("result.pollingActive")}</strong>
              <span style={{ fontFamily: "var(--mono)" }}>{pct}%</span>
            </div>
            <div className="tool-center-progress-bar">
              <i style={{ width: `${Math.min(100, Math.max(5, pct))}%` }} />
            </div>
          </div>
        )}

        {run.error_message && (
          <div
            role="alert"
            style={{
              padding: "8px 10px",
              background: "var(--err-50)",
              border: "1px solid var(--err-100)",
              color: "var(--err)",
              fontSize: 12,
              whiteSpace: "pre-wrap",
            }}
          >
            {run.error_message}
          </div>
        )}

        {webHandoff && (
          <div className="studio-web-handoff-card" data-testid="video-web-handoff-card">
            <div style={{ display: "grid", gap: 3 }}>
              <strong style={{ fontSize: 13 }}>
                {isFlowAutoRun
                  ? t("video.flowAutoHandoffTitle")
                  : isFlowRun
                    ? t("video.flowWebHandoffTitle")
                    : t("video.webHandoffTitle")}
              </strong>
              <span style={{ fontSize: 12, color: "var(--ink-3)" }}>
                {isFlowAutoRun && run.status === "awaiting_upload" && run.error_message
                  ? t("video.autoFallbackHint")
                  : t("video.webHandoffSubtitle")}
              </span>
            </div>

            {isFlowRun && (
              <div className="studio-web-handoff-tip">{t("video.flowWorkflowTip")}</div>
            )}

            <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
              <button
                type="button"
                className="btn sm"
                data-testid="video-copy-prompt-btn"
                onClick={() => void handleCopyPrompt()}
              >
                {copiedPrompt ? t("video.webStep1Copied") : t("video.webStep1Copy")}
              </button>
              {webHandoff.reference_download_url && (
                <a
                  href={webHandoff.reference_download_url}
                  download={`step1-ref-v${run.id}.png`}
                  className="btn sm"
                  data-testid="video-download-ref-btn"
                >
                  {t("video.webStep2DownloadRef")}
                </a>
              )}
              <a
                href={openStudioHref}
                target="_blank"
                rel="noreferrer"
                className="btn sm primary"
                data-testid="video-open-studio-btn"
              >
                {webHandoff.external_url
                  ? t("video.webStep3OpenEdit")
                  : isFlowRun
                    ? t("video.webStep3OpenFlow")
                    : t("video.webStep3OpenStudio")}
              </a>
            </div>

            {isFlowRun && (
              <div className="studio-web-handoff-secondary" data-testid="video-secondary-edit-panel">
                <strong style={{ fontSize: 12 }}>{t("video.secondaryTitle")}</strong>
                <label className="tool-center-field" style={{ gap: 4 }}>
                  <span style={{ fontSize: 11.5 }}>{t("video.secondaryUrlLabel")}</span>
                  <div className="studio-web-handoff-url-row">
                    <input
                      type="url"
                      className="input"
                      data-testid="video-external-url-input"
                      value={externalUrlDraft}
                      placeholder={t("video.secondaryUrlPlaceholder")}
                      onChange={(e) => {
                        setDraftUrlOverride(e.target.value);
                        setUrlSaved(false);
                      }}
                    />
                    <button
                      type="button"
                      className="btn sm"
                      data-testid="video-save-url-btn"
                      disabled={savingUrl}
                      onClick={() => void handleSaveExternalUrl()}
                    >
                      {savingUrl
                        ? t("video.secondarySavingUrl")
                        : urlSaved
                          ? t("video.secondarySavedUrl")
                          : t("video.secondarySaveUrl")}
                    </button>
                  </div>
                </label>

                {secondaryEditPresets.length > 0 && (
                  <div className="studio-web-handoff-presets">
                    {secondaryEditPresets.map((preset) => (
                      <button
                        key={preset.key}
                        type="button"
                        className={`btn sm${selectedSecondaryKey === preset.key ? " active" : ""}`}
                        data-testid={`secondary-preset-${preset.key}`}
                        onClick={() =>
                          setSelectedSecondaryKey((prev) => (prev === preset.key ? "" : preset.key))
                        }
                      >
                        {preset.label}
                      </button>
                    ))}
                  </div>
                )}

                <div className="studio-web-handoff-url-row">
                  <input
                    type="text"
                    className="input"
                    data-testid="video-secondary-note-input"
                    value={secondaryNote}
                    placeholder={t("video.secondaryNotePlaceholder")}
                    onChange={(e) => setSecondaryNote(e.target.value)}
                  />
                  <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                    <button
                      type="button"
                      className="btn sm primary"
                      data-testid="video-auto-secondary-edit-btn"
                      disabled={!canAutoSecondaryEdit}
                      title={!savedEditUrl ? t("video.autoSecondaryNeedUrl") : undefined}
                      onClick={() => onTriggerFlowEdit(run.id, selectedSecondaryKey, secondaryNote)}
                    >
                      {autoEditing || isActiveStatus(run.status)
                        ? t("video.autoSecondaryRunning")
                        : t("video.autoSecondaryBtn")}
                    </button>
                    <button
                      type="button"
                      className="btn sm"
                      data-testid="video-copy-secondary-prompt-btn"
                      onClick={() => void handleCopySecondaryPrompt()}
                    >
                      {copiedSecondary ? t("video.secondaryCopiedBtn") : t("video.secondaryCopyBtn")}
                    </button>
                  </div>
                </div>
              </div>
            )}

            <div style={{ display: "grid", gap: 6, paddingTop: 6, borderTop: "1px dashed var(--line)" }}>
              <strong style={{ fontSize: 12 }}>{t("video.webStep4UploadTitle")}</strong>
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
                <label className={`btn sm cyan${attaching ? " disabled" : ""}`}>
                  <Ico name="plus" size={11} />
                  <span>
                    {attaching
                      ? t("video.webStep4Uploading")
                      : run.status === "done"
                        ? t("video.webStep4ReplaceBtn")
                        : t("video.webStep4UploadBtn")}
                  </span>
                  <input
                    type="file"
                    accept={VIDEO_ACCEPT}
                    style={{ display: "none" }}
                    data-testid="video-attach-input"
                    disabled={attaching}
                    onChange={(e) => {
                      const file = e.target.files?.[0];
                      e.target.value = "";
                      if (file) onAttachVideo(run.id, file);
                    }}
                  />
                </label>
                <span style={{ fontSize: 11.5, color: "var(--ink-3)" }}>{t("video.webStep4Hint")}</span>
              </div>
            </div>
          </div>
        )}

        {videoSrc && (
          <div style={{ display: "grid", gap: 8 }}>
            <div className="studio-video-player-wrap">
              <video key={videoSrc} src={videoSrc} controls playsInline>
                <track kind="captions" />
              </video>
            </div>
            <div>
              <a
                href={videoSrc}
                download={`video-run-${run.id}${revisionCount > 0 ? `-v${revisionCount}` : ""}.mp4`}
                className="btn sm primary"
              >
                {t("video.downloadVideo")}
              </a>
            </div>
          </div>
        )}

        <details className="tool-center-details">
          <summary>{t("result.assembledPrompt")}</summary>
          <pre className="tool-center-pre">{run.prompt}</pre>
        </details>
        <details className="tool-center-details">
          <summary>{t("result.rawAudit")}</summary>
          <pre className="tool-center-pre">{JSON.stringify(run.audit, null, 2)}</pre>
        </details>
      </div>
    </section>
  );
}
