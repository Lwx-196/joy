import { expect, type APIRequestContext } from "@playwright/test";

export type RenderHistoryTarget = {
  caseId: number;
  brand: string;
  template: string;
  snapshots: { filename: string; archived_at: string; size_bytes: number }[];
};

export type SourceOverrideTarget = {
  caseId: number;
  filename: string;
};

export type ImageWorkbenchTarget = {
  caseId: number;
  searchTerm: string;
};

type CaseListItem = { id: number };

function uniqueIds(ids: Array<number | null | undefined>) {
  return Array.from(new Set(ids.filter((id): id is number => Number.isFinite(id))));
}

function envCaseIds(name: string) {
  return String(process.env[name] || "")
    .split(",")
    .map((item) => Number(item.trim()))
    .filter((id) => Number.isFinite(id));
}

async function jsonOrNull(resp: Awaited<ReturnType<APIRequestContext["get"]>>) {
  if (!resp.ok()) return null;
  return resp.json();
}

export async function listRealCaseIds(request: APIRequestContext, limit = 200) {
  const resp = await request.get(`/api/cases?page=1&page_size=${limit}`);
  expect(resp.ok(), "GET /api/cases should succeed").toBeTruthy();
  const payload = await resp.json();
  const items = Array.isArray(payload?.items) ? payload.items as CaseListItem[] : [];
  return items.map((item) => Number(item.id)).filter((id) => Number.isFinite(id));
}

export async function findCaseWithRenderHistory(
  request: APIRequestContext,
  opts: { minSnapshots?: number; brand?: string; template?: string } = {},
): Promise<RenderHistoryTarget | null> {
  const brand = opts.brand || "fumei";
  const template = opts.template || "tri-compare";
  const stressScope = uniqueIds([
    ...envCaseIds("STRESS_HISTORY_CASE_ID"),
    ...envCaseIds("STRESS_SELECTED_CASE_IDS"),
    ...envCaseIds("STRESS_CASE_ID"),
  ]);
  const candidateIds = uniqueIds([
    ...stressScope,
    ...(stressScope.length ? [] : [126, ...(await listRealCaseIds(request))]),
  ]);
  for (const caseId of candidateIds) {
    const resp = await request.get(
      `/api/cases/${caseId}/render/history?brand=${encodeURIComponent(brand)}&template=${encodeURIComponent(template)}`,
    );
    const payload = await jsonOrNull(resp);
    const snapshots = Array.isArray(payload?.snapshots) ? payload.snapshots : [];
    if (snapshots.length >= (opts.minSnapshots || 1)) {
      return { caseId, brand, template, snapshots };
    }
  }
  return null;
}

export async function findSourceOverrideTarget(request: APIRequestContext): Promise<SourceOverrideTarget | null> {
  const stressScope = uniqueIds([
    ...envCaseIds("SOURCE_OVERRIDE_CASE_ID"),
    ...envCaseIds("STRESS_SELECTED_CASE_IDS"),
    ...envCaseIds("STRESS_CASE_ID"),
  ]);
  const candidateIds = uniqueIds([
    ...stressScope,
    ...(stressScope.length ? [] : [126, ...(await listRealCaseIds(request))]),
  ]);
  for (const caseId of candidateIds) {
    const resp = await request.get(`/api/cases/${caseId}`);
    const detail = await jsonOrNull(resp);
    if (!detail) continue;
    const imageFiles: string[] = Array.isArray(detail?.meta?.image_files) ? detail.meta.image_files : [];
    const metadata = new Map<string, Record<string, unknown>>(
      (Array.isArray(detail?.skill_image_metadata) ? detail.skill_image_metadata : [])
        .filter((item: { filename?: string | null }) => item.filename)
        .map((item: { filename: string }) => [item.filename, item]),
    );
    const filename = imageFiles.find((name) => {
      const meta = metadata.get(name);
      return (
        meta?.phase === "before" &&
        meta?.phase_source !== "manual" &&
        meta?.phase_override_source !== "manual" &&
        meta?.view_override_source !== "manual"
      );
    });
    if (filename) return { caseId, filename };
  }
  return null;
}

export async function findImageWorkbenchTarget(request: APIRequestContext): Promise<ImageWorkbenchTarget | null> {
  const scopedCaseIds = uniqueIds([...envCaseIds("STRESS_SELECTED_CASE_IDS"), ...envCaseIds("STRESS_CASE_ID")]);
  const urls = scopedCaseIds.length
    ? scopedCaseIds.map((id) => ({ caseId: id, url: `/api/image-workbench/queue?status=all&limit=50&case_id=${id}` }))
    : [{ caseId: 0, url: "/api/image-workbench/queue?status=all&limit=50" }];
  for (const { caseId, url } of urls) {
    const resp = await request.get(url);
    const payload = await jsonOrNull(resp);
    const items = Array.isArray(payload?.items) ? payload.items : [];
    for (const item of items as Record<string, unknown>[]) {
      if (!item.filename && !item.customer_raw && !item.case_title) continue;
      const previewUrl = typeof item.preview_url === "string" ? item.preview_url : "";
      if (previewUrl) {
        const preview = await request.get(previewUrl);
        if (!preview.ok()) continue;
      }
      return {
        caseId: Number(item.case_id || caseId),
        searchTerm: String(item.filename || item.customer_raw || item.case_title),
      };
    }
  }
  return null;
}

export async function findSupplementCandidateCaseId(request: APIRequestContext) {
  const scopedCaseIds = uniqueIds([...envCaseIds("STRESS_SELECTED_CASE_IDS"), ...envCaseIds("STRESS_CASE_ID")]);
  const candidateIds = scopedCaseIds.length ? scopedCaseIds : await listRealCaseIds(request, 50);
  for (const caseId of candidateIds) {
    const resp = await request.get(`/api/image-workbench/supplement-candidates?target_case_id=${caseId}&limit_per_gap=3`);
    const payload = await jsonOrNull(resp);
    const gaps = Array.isArray(payload?.gaps) ? payload.gaps : [];
    if (gaps.some((gap: Record<string, unknown>) => Array.isArray(gap.candidates) && gap.candidates.length > 0)) {
      return caseId;
    }
  }
  return null;
}
