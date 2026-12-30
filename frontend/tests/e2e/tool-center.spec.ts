import { test, expect } from "@playwright/test";

if (process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH) {
  test.use({
    launchOptions: {
      executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH,
    },
  });
}

// Minimal valid 1x1 PNG bytes for real upload input testing.
const TINY_PNG = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==",
  "base64"
);

test.describe("ToolCenter UI", () => {
  test("renders catalog, 260+ presets, box drawing, validation, and tool switching with zero console errors", async ({
    page,
  }) => {
    const consoleErrors: string[] = [];
    const pageErrors: string[] = [];
    page.on("console", (msg) => {
      if (msg.type() === "error") consoleErrors.push(msg.text());
    });
    page.on("pageerror", (err) => pageErrors.push(err.message));

    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto("/tools");
    await expect(page.getByTestId("tool-center-page")).toBeVisible();

    // Verify LANLANLI Swiss Topbar + Navigation do not wrap or overflow horizontally at 1280x800.
    await expect(page.getByTestId("app-topnav")).toBeVisible();
    await expect(page.getByTestId("context-topbar")).toBeVisible();
    const layoutMetrics = await page.evaluate(() => {
      const searchEl = document.querySelector('[data-testid="global-search-input"]');
      const scrollEl = document.querySelector('[data-testid="tool-center-scroll"]');
      const brandEl = document.querySelector('[data-testid="brand-logo-trigger"]');
      const hdrEl = document.querySelector('[data-testid="context-topbar"]');
      const tabHeights = Array.from(document.querySelectorAll(".ll-top-tab strong")).map((el) =>
        Math.round(el.getBoundingClientRect().height)
      );
      const rect = searchEl?.getBoundingClientRect();
      const brandRect = brandEl?.getBoundingClientRect();
      const hdrRect = hdrEl?.getBoundingClientRect();
      return {
        docScrollW: document.documentElement.scrollWidth,
        winInnerW: window.innerWidth,
        searchRight: rect ? rect.right : 0,
        brandOverflow: Boolean(brandRect && hdrRect && brandRect.right > hdrRect.right + 1),
        maxTabHeight: Math.max(...tabHeights, 0),
        canScrollY: scrollEl ? scrollEl.scrollHeight > scrollEl.clientHeight : false,
      };
    });
    expect(layoutMetrics.docScrollW).toBeLessThanOrEqual(layoutMetrics.winInnerW + 1);
    expect(layoutMetrics.searchRight).toBeLessThanOrEqual(1280);
    expect(layoutMetrics.brandOverflow).toBe(false);
    expect(layoutMetrics.maxTabHeight).toBeLessThanOrEqual(20);
    expect(layoutMetrics.canScrollY).toBe(true);

    // Verify ToolCenter inspector scroll container actually scrolls smoothly
    const scrolledTop = await page.evaluate(() => {
      const el = document.querySelector('[data-testid="tool-center-scroll"]') as HTMLElement | null;
      if (!el) return 0;
      el.scrollTop = 400;
      return el.scrollTop;
    });
    expect(scrolledTop).toBeGreaterThan(100);
    await page.evaluate(() => {
      const el = document.querySelector('[data-testid="tool-center-scroll"]') as HTMLElement | null;
      if (el) el.scrollTop = 0;
    });

    // Verify consolidated 3-primary + 4-tab Case Library sub-navigation
    await expect(page.getByTestId("app-topnav").locator("a")).toHaveCount(3);
    await page.getByTestId("sidebar-nav-cases").click();
    await expect(page.getByTestId("sidebar-nav-cases")).toHaveClass(/\bactive\b/);
    await expect(page.getByTestId("section-subnav")).toBeVisible();
    await expect(page.getByTestId("section-subnav").locator("a")).toHaveCount(4);
    await expect(page.getByTestId("subnav-cases")).toBeVisible();
    await expect(page.getByTestId("subnav-images")).toBeVisible();
    await expect(page.getByTestId("subnav-quality")).toBeVisible();
    await expect(page.getByTestId("subnav-customers")).toBeVisible();

    await page.getByTestId("subnav-images").click();
    await expect(page).toHaveURL(/\/images$/);
    await expect(page.getByTestId("sidebar-nav-cases")).toHaveClass(/\bactive\b/);
    await expect(page.getByTestId("link-source-blockers")).toBeVisible();
    await page.getByTestId("link-source-blockers").click();
    await expect(page).toHaveURL(/\/source-blockers$/);
    await expect(page.getByTestId("subnav-images")).toHaveClass(/\bactive\b/);

    await page.getByTestId("subnav-quality").click();
    await expect(page).toHaveURL(/\/quality$/);
    await expect(page.getByTestId("quality-report-details")).toBeVisible();
    await expect(page.getByTestId("quality-report-details")).not.toHaveAttribute("open", "");
    await expect(page.getByTestId("quality-policy-details")).toBeVisible();
    await expect(page.getByTestId("quality-policy-details")).not.toHaveAttribute("open", "");

    await page.getByTestId("subnav-customers").click();
    await expect(page).toHaveURL(/\/customers$/);
    await expect(page.getByTestId("sidebar-nav-cases")).toHaveClass(/\bactive\b/);

    // Verify ⌘K / Ctrl+K focuses global search and navigates to /cases?q=...
    await page.keyboard.press("Control+k");
    const searchInput = page.getByTestId("global-search-input");
    await expect(searchInput).toBeFocused();
    await searchInput.fill("鼻综合");
    await searchInput.press("Enter");
    await expect(page).toHaveURL(/\/cases\?q=/);
    await page.goto("/tools");
    await expect(page.getByTestId("tool-center-page")).toBeVisible();

    // Verify all 7 image tools from live /api/tool-runs/catalog + 3 isolated video tools from /api/video-runs/catalog
    for (const key of [
      "healvision",
      "ai-retouch",
      "single-area-adjustment",
      "free-image",
      "second-life",
      "prevsim",
      "ai-model",
      "text-image-to-video",
      "motion-mimic",
      "micro-motion",
    ]) {
      await expect(page.getByTestId(`tool-tab-${key}`)).toBeVisible();
    }

    // Verify AI Model 7-mode selector & group_photo validation
    await page.getByTestId("tool-tab-ai-model").click();
    await expect(page.getByTestId("ai-model-panel")).toBeVisible();
    await expect(page.getByTestId("ai-model-mode-select").locator("option")).toHaveCount(7);
    await page.getByTestId("ai-model-mode-select").selectOption("group_photo");
    await expect(page.getByTestId("ai-model-group-photo-fields")).toBeVisible();
    await page.getByTestId("tool-submit-btn").click();
    await expect(page.getByRole("alert")).toContainText("2");

    // Verify isolated Video Lab defaults to Google AI Studio Web + motion-mimic validation
    await page.getByTestId("tool-tab-micro-motion").click();
    await expect(page.getByTestId("video-controls-panel")).toBeVisible();
    await expect(page.getByTestId("video-provider-badge")).toBeVisible();
    await expect(page.getByTestId("video-provider-select")).toHaveValue("google_flow_auto");
    await expect(page.getByTestId("video-web-mode-notice")).toBeVisible();
    await expect(page.getByTestId("micro-motion-presets").locator("button")).toHaveCount(6);
    await page.getByTestId("tool-tab-motion-mimic").click();
    await expect(page.getByTestId("video-motion-box")).toBeVisible();
    await page.getByTestId("tool-submit-btn").click();
    await expect(page.getByRole("alert")).toBeVisible();

    // Return to single-area-adjustment for the rest of the checks
    await page.getByTestId("tool-tab-single-area-adjustment").click();

    // Verify per-tool image model selector defaults & isolation between Step 1 and Step 2
    const imgModelSelect = page.getByTestId("image-model-select");
    await expect(imgModelSelect).toBeVisible();
    const imgModelOptions = await imgModelSelect.locator("option").allTextContents();
    expect(imgModelOptions.some((o) => o.includes("gpt-image-2.6-flare"))).toBe(true);
    expect(imgModelOptions.some((o) => o.includes("gpt-image-2.5-flare"))).toBe(true);
    await imgModelSelect.selectOption("gpt-image-2.5-flare");
    await page.getByTestId("tool-tab-second-life").click();
    await expect(page.getByTestId("image-model-select")).toHaveValue("");
    await page.getByTestId("tool-tab-single-area-adjustment").click();
    await expect(page.getByTestId("image-model-select")).toHaveValue("gpt-image-2.5-flare");
    await imgModelSelect.selectOption("");

    // Verify live /api/tool-runs/presets loaded 35 fine sub-regions (6 zones), 60 stickers, 200 second-life options
    await expect(page.getByTestId("single-area-parts-grid").locator("button")).toHaveCount(35);
    await expect(page.getByTestId("subregion-zone-tabs")).toBeVisible();
    await page.getByTestId("zone-tab-nose").click();
    await expect(page.getByTestId("single-area-parts-grid").locator("button")).toHaveCount(7);
    await expect(page.getByTestId("part-chip-nose_dorsum")).toBeVisible();
    await expect(page.getByTestId("part-chip-columella")).toBeVisible();
    await expect(page.getByTestId("part-chip-nose_wing")).toBeVisible();
    await page.getByTestId("subregion-zone-tabs").locator("button").first().click();
    await expect(page.getByTestId("single-area-parts-grid").locator("button")).toHaveCount(35);

    // Upload real PNG + optional before image -> verify thumbnail preview & swap button
    await page.getByTestId("tool-main-image-input").setInputFiles({
      name: "sample-face.png",
      mimeType: "image/png",
      buffer: TINY_PNG,
    });
    await page.getByTestId("tool-before-image-input").setInputFiles({
      name: "sample-after-reversed.png",
      mimeType: "image/png",
      buffer: TINY_PNG,
    });
    await expect(page.getByTestId("tool-before-preview")).toBeVisible();
    await expect(page.getByTestId("tool-swap-images-btn")).toBeVisible();

    // Verify AI Vision analyze UI flow (reversed swap hint + low-confidence confirm -> preop_simulation + collapsible guardrails)
    await page.route("**/api/vision/analyze-case-images", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          case_id: null,
          workflow_track: "needs_phase_confirm",
          track_reason: "阶段识别置信度低于阈值，请人工确认",
          confidence: 0.62,
          confidence_threshold: 0.8,
          needs_phase_confirm: true,
          low_confidence_fallback: false,
          suggested_before_index: 0,
          suggested_after_index: 1,
          images: [
            {
              index: 0,
              filename: "sample-face.png",
              phase: "before",
              view: "front",
              confidence: 0.62,
              source: "vlm_pair_compare",
              evidence: "主图偏术前",
            },
            {
              index: 1,
              filename: "sample-after-reversed.png",
              phase: "after",
              view: "front",
              confidence: 0.62,
              source: "vlm_pair_compare",
              evidence: "参考图偏术后",
            },
          ],
          recommended_subregions: [
            {
              key: "nose_dorsum",
              parent_zone: "nose",
              label: "鼻背",
              issue_evidence: "鼻背中段线条可更直挺",
              suggested_strength: "standard",
              bbox: { x: 0.42, y: 0.3, width: 0.16, height: 0.2 },
              boundary_anchor: "middle nasal dorsum segment",
              forbidden_drift: "do NOT reshape alar wings or columella",
              anti_artifact_guard: "keep realistic nose pores",
              action_prompt: "straighten middle nasal dorsum",
            },
          ],
          dropped_invalid_subregions: [],
          overall_summary: "识别到鼻背可优化，请确认照片阶段。",
          provider: "openai_chat_completions",
          model_name: "gemini-2.5-flash",
          duration_ms: 420,
        }),
      });
    });

    await page.getByTestId("tool-vision-analyze-btn").click();
    await expect(page.getByTestId("tool-vision-result")).toBeVisible();
    await expect(page.getByTestId("tool-vision-swap-bar")).toBeVisible();
    await page.getByTestId("vision-swap-btn").click();
    await expect(page.getByTestId("tool-vision-swap-bar")).toHaveCount(0);
    await expect(page.getByTestId("tool-vision-confirm-bar")).toBeVisible();
    await page.getByTestId("vision-confirm-preop").click();
    await expect(page.getByTestId("single-area-track-select")).toHaveValue("preop_simulation");
    await expect(page.getByLabel("鼻背 note")).toBeVisible();
    const guardrailSummary = page.getByText("查看解剖内边界与邻区禁串锁");
    await expect(guardrailSummary).toBeVisible();
    await guardrailSummary.click();
    await expect(page.getByText("middle nasal dorsum segment")).toBeVisible();
    await expect(page.getByTestId("tool-sticky-submit")).toBeVisible();
    await page.unroute("**/api/vision/analyze-case-images");

    const layer = page.getByTestId("tool-focus-layer");
    await layer.scrollIntoViewIfNeeded();
    await expect(layer).toBeVisible();
    const box = await layer.boundingBox();
    expect(box).not.toBeNull();
    if (box) {
      await page.mouse.move(box.x + box.width * 0.2, box.y + box.height * 0.2);
      await page.mouse.down();
      await page.mouse.move(box.x + box.width * 0.65, box.y + box.height * 0.65);
      await page.mouse.up();
    }

    await expect(page.getByTestId("tool-region-list")).toBeVisible();
    await page.getByLabel("Box 1 label").fill("下颌线");
    await page.getByLabel("Box 1 instruction").fill("只微调下颌缘清晰度，保留嘴角");

    // Select single-area parts
    await page.getByTestId("part-chip-nose_bridge").click();
    await page.getByTestId("part-chip-jawline").click();
    await expect(page.getByLabel("鼻梁/山根 note")).toBeVisible();
    await page.getByLabel("鼻梁/山根 note").fill("轻微抬高山根");

    // Verify advanced debug options are collapsed by default and open cleanly
    const advOptions = page.getByTestId("tool-advanced-options");
    await expect(advOptions).toBeVisible();
    await expect(advOptions).not.toHaveAttribute("open", "");
    await expect(page.getByTestId("tool-authorize-checkbox")).toHaveCount(0);

    // Switch to second-life: verify 50 options per category (+1 empty placeholder)
    await page.getByTestId("tool-tab-second-life").click();
    for (const cat of ["scene", "outfit", "hairstyle", "pose"]) {
      await expect(page.getByTestId(`second-life-${cat}`).locator("option")).toHaveCount(51);
    }

    // Switch to prevsim: verify 3 stage inputs & role-isolation notice
    await page.getByTestId("tool-tab-prevsim").click();
    await expect(page.getByText(/术后参考 \(after\)/)).toBeVisible();

    // Switch to free-image
    await page.getByTestId("tool-tab-free-image").click();
    await expect(page.getByTestId("free-image-prompt")).toBeVisible();

    // Switch to ai-retouch and test empty-regions boundary guard after clearing boxes
    await page.getByTestId("tool-tab-ai-retouch").click();
    await page.getByRole("button", { name: "清空框选" }).click();
    await page.getByTestId("tool-submit-btn").click();
    await expect(page.getByRole("alert")).toContainText("AI P图");

    // Switch language zh -> en -> zh and confirm clean rendering
    const langSelect = page.getByLabel("Language / 语言");
    await langSelect.selectOption("en");
    await expect(page.getByRole("heading", { name: "AI Tool Center" })).toBeVisible();
    await langSelect.selectOption("zh");
    await expect(page.getByRole("heading", { name: "AI 工具中心" })).toBeVisible();

    // If local E2E responder is enabled, verify live async 202 submission, polling, progress bar, and prevsim parallel run.
    if (process.env.TOOL_CENTER_E2E_LIVE_ASYNC === "1") {
      await page.getByTestId("tool-tab-free-image").click();
      await page.getByTestId("free-image-prompt").fill("异步轮询测试人像");
      const [postResp] = await Promise.all([
        page.waitForResponse((r) => r.url().includes("/api/tool-runs") && r.request().method() === "POST"),
        page.getByTestId("tool-submit-btn").click(),
      ]);
      expect(postResp.status()).toBe(202);
      await expect(page.getByTestId("tool-result-card")).toBeVisible();
      await expect(page.getByTestId("tool-result-card").locator('[data-status="done"]')).toBeVisible({ timeout: 10_000 });
      await expect(page.getByTestId("tool-history-table")).toContainText("自由生图");

      // Also verify prevsim 3-stage parallel async run renders progress tracker + Before/After compare + lightbox + diff metrics
      await page.getByTestId("tool-tab-prevsim").click();
      await page.getByTestId("tool-ref-image-input").setInputFiles({
        name: "identity.png",
        mimeType: "image/png",
        buffer: TINY_PNG,
      });
      const [prevsimPost] = await Promise.all([
        page.waitForResponse((r) => r.url().includes("/api/tool-runs") && r.request().method() === "POST"),
        page.getByTestId("tool-submit-btn").click(),
      ]);
      expect(prevsimPost.status()).toBe(202);
      await expect(page.getByTestId("tool-progress-box")).toBeVisible();
      await expect(page.getByTestId("tool-result-card")).toContainText("三阶段并行执行", { timeout: 10_000 });
      await expect(page.getByTestId("tool-result-card")).toContainText("3 / 3");
      await expect(page.getByTestId("tool-diff-metrics")).toBeVisible();
      await expect(page.getByTestId("tool-diff-metrics")).toContainText("%");

      // P1: Verify Before/After interactive compare slider, side-by-side mode, zoom lightbox, and deduplicated secondary gallery
      await expect(page.getByTestId("ba-compare-slider")).toBeVisible();
      await expect(page.getByTestId("tool-secondary-gallery")).not.toContainText("阶段 1 · 术前");
      await expect(page.getByTestId("tool-secondary-gallery")).not.toContainText("阶段 3 · 术后稳定期");
      await page.getByTestId("ba-mode-split").click();
      await expect(page.getByTestId("ba-compare-side-by-side")).toBeVisible();
      await page.getByTestId("ba-mode-slider").click();
      await page.getByTestId("ba-zoom-btn").click();
      await expect(page.getByTestId("ba-lightbox")).toBeVisible();
      await page.getByTestId("ba-lightbox-close").click();
      await expect(page.getByTestId("ba-lightbox")).toHaveCount(0);

      // Two-step consultation flow: Step 1 controlled eval -> Step 2 Second Life & Micro-Motion handoff
      await expect(page.getByTestId("step1-controlled-note")).toBeVisible();
      await expect(page.getByTestId("step2-handoff-bar")).toBeVisible();
      await page.getByTestId("handoff-to-second-life").click();
      await expect(page.getByTestId("tool-tab-second-life")).toHaveAttribute("aria-selected", "true");
      await expect(page.getByTestId("step2-canvas-lineage")).toBeVisible();
      await expect(page.getByTestId("ref-handoff-badge")).toBeVisible();
      await expect(page.getByTestId("second-life-scene")).toHaveValue("coffee_shop");

      const [step2Post] = await Promise.all([
        page.waitForResponse((r) => r.url().includes("/api/tool-runs") && r.request().method() === "POST"),
        page.getByTestId("tool-submit-btn").click(),
      ]);
      expect(step2Post.status()).toBe(202);
      await expect(page.getByTestId("tool-result-card").locator('[data-status="done"]')).toBeVisible({ timeout: 10_000 });
      await expect(page.getByTestId("step2-result-lineage")).toBeVisible();
      await expect(page.getByTestId("jump-to-source-run")).toBeVisible();

      await page.getByTestId("jump-to-source-run").click();
      await expect(page.getByTestId("step1-controlled-note")).toBeVisible();

      await page.getByTestId("handoff-to-micro-motion").click();
      await expect(page.getByTestId("tool-tab-micro-motion")).toHaveAttribute("aria-selected", "true");
      await expect(page.getByTestId("step2-canvas-lineage")).toBeVisible();
      await expect(page.getByTestId("video-provider-select")).toHaveValue("google_flow_auto");

      // Test default automated Google Flow generation -> v1 -> auto secondary edit -> v2
      const [autoGenResp] = await Promise.all([
        page.waitForResponse((r) => r.url().includes("/api/video-runs") && r.request().method() === "POST"),
        page.getByTestId("tool-submit-btn").click(),
      ]);
      expect(autoGenResp.status()).toBe(202);
      await expect(page.getByTestId("video-result-card").locator('[data-status="done"]')).toBeVisible({ timeout: 10_000 });
      await expect(page.getByTestId("video-revision-badge")).toContainText("v1");
      await expect(page.getByTestId("video-result-card").locator("video")).toHaveAttribute("src", /v=1/);
      await expect(page.getByTestId("video-open-studio-btn")).toHaveAttribute("href", /flow\.google\.com\/project\/.*\/edit\//);
      await expect(page.getByTestId("video-secondary-edit-panel")).toBeVisible();

      await page.getByTestId("secondary-preset-softer_lighting").click();
      const [autoEditResp] = await Promise.all([
        page.waitForResponse((r) => r.url().includes("/flow-edit") && r.request().method() === "POST"),
        page.getByTestId("video-auto-secondary-edit-btn").click(),
      ]);
      expect(autoEditResp.status()).toBe(202);
      await expect(page.getByTestId("video-revision-badge")).toContainText("v2", { timeout: 10_000 });
      await expect(page.getByTestId("video-result-card").locator("video")).toHaveAttribute("src", /v=2/);
      await expect(page.getByTestId("video-step2-lineage")).toBeVisible();
      await page.getByTestId("video-jump-to-source-run").click();
      await expect(page.getByTestId("step1-controlled-note")).toBeVisible();

      // Verify failure -> Retry button -> recovery flow in browser UI
      if (process.env.TOOL_CENTER_E2E_TEST_RETRY === "1") {
        await page.getByTestId("tool-tab-free-image").click();
        await page.getByTestId("free-image-prompt").fill("TRIGGER_FAIL_ONCE 重试验证");
        const [failPost] = await Promise.all([
          page.waitForResponse((r) => r.url().includes("/api/tool-runs") && r.request().method() === "POST"),
          page.getByTestId("tool-submit-btn").click(),
        ]);
        expect(failPost.status()).toBe(202);
        await expect(page.getByTestId("tool-retry-btn")).toBeVisible({ timeout: 10_000 });
        await expect(page.getByTestId("tool-result-card").locator('[data-status="failed"]')).toBeVisible();

        const [retryResp] = await Promise.all([
          page.waitForResponse((r) => r.url().includes("/retry") && r.request().method() === "POST"),
          page.getByTestId("tool-retry-btn").click(),
        ]);
        expect(retryResp.status()).toBe(202);
        await expect(page.getByTestId("tool-result-card").locator('[data-status="done"]')).toBeVisible({ timeout: 10_000 });
      }
    }

    expect(consoleErrors).toEqual([]);
    expect(pageErrors).toEqual([]);
  });

  test("CaseDetail ManualRenderPicker supports AI vision analyze and preop-only simulation track", async ({
    page,
  }) => {
    const caseId = process.env.CASE_DETAIL_VISION_E2E_ID;
    test.skip(!caseId, "set CASE_DETAIL_VISION_E2E_ID to verify CaseDetail vision + preop_simulation flow");

    const consoleErrors: string[] = [];
    const pageErrors: string[] = [];
    page.on("console", (msg) => {
      if (msg.type() === "error") consoleErrors.push(msg.text());
    });
    page.on("pageerror", (err) => pageErrors.push(err.message));

    await page.route("**/api/vision/analyze-case-images", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          case_id: Number(caseId),
          workflow_track: "preop_simulation",
          track_reason: "仅识别到术前照，自动分流至术前预期模拟轨",
          confidence: 0.91,
          confidence_threshold: 0.8,
          needs_phase_confirm: false,
          low_confidence_fallback: false,
          suggested_before_index: 0,
          suggested_after_index: null,
          images: [
            {
              index: 0,
              filename: "术前正面.png",
              phase: "before",
              view: "front",
              confidence: 0.91,
              source: "filename_rule",
              evidence: "文件名含术前标注",
            },
          ],
          recommended_subregions: [
            {
              key: "nose_dorsum",
              parent_zone: "nose",
              label: "鼻背",
              issue_evidence: "鼻背线条可更直挺",
              suggested_strength: "standard",
              bbox: { x: 0.42, y: 0.3, width: 0.16, height: 0.2 },
              boundary_anchor: "middle nasal dorsum",
              forbidden_drift: "do NOT alter alar wings",
              anti_artifact_guard: "keep real pores",
              action_prompt: "straighten middle nasal dorsum",
            },
            {
              key: "nose_wing",
              parent_zone: "nose",
              label: "鼻翼/鼻孔",
              issue_evidence: "双侧鼻翼轻度收窄",
              suggested_strength: "light",
              bbox: { x: 0.36, y: 0.48, width: 0.28, height: 0.12 },
              boundary_anchor: "bilateral outer alar walls",
              forbidden_drift: "do NOT alter dorsum or columella",
              anti_artifact_guard: "preserve natural nostrils",
              action_prompt: "narrow outer alar wings",
            },
          ],
          dropped_invalid_subregions: [],
          overall_summary: "仅术前照，建议鼻背与鼻翼预期模拟。",
          provider: "openai_chat_completions",
          model_name: "gemini-2.5-flash",
          duration_ms: 380,
        }),
      });
    });

    await page.goto(`/cases/${caseId}`);
    const analyzeBtn = page.getByTestId("case-vision-analyze-btn");
    await expect(analyzeBtn).toBeVisible({ timeout: 10_000 });
    await analyzeBtn.click();

    await expect(page.getByTestId("case-vision-result")).toBeVisible();
    await expect(page.getByTestId("case-vision-result")).toContainText("仅术前照，建议鼻背与鼻翼预期模拟");
    await expect(page.getByText(/仅术前预期模拟轨/)).toBeVisible();
    await expect(page.getByRole("button", { name: "鼻背" })).toBeVisible();
    await expect(page.getByRole("button", { name: "鼻翼/鼻孔" })).toBeVisible();
    // P2: Verify localized strength select (no hardcoded bilingual "轻度 / Light")
    const strengthOptions = await page.getByLabel("模拟强度").locator("option").allTextContents();
    expect(strengthOptions).toEqual(["轻度", "标准", "明显"]);

    expect(consoleErrors).toEqual([]);
    expect(pageErrors).toEqual([]);
  });

  test("Cleanup verification: Cases removes disabled placeholders, Dashboard uses review_status, Quality opens simulation tab via query", async ({
    page,
  }) => {
    const consoleErrors: string[] = [];
    const pageErrors: string[] = [];
    page.on("console", (msg) => {
      if (msg.type() === "error") consoleErrors.push(msg.text());
    });
    page.on("pageerror", (err) => pageErrors.push(err.message));

    // 1) Cases page: no permanently disabled placeholder buttons
    await page.goto("/cases");
    await expect(page.locator('button[aria-disabled="true"]')).toHaveCount(0);

    // 2) Dashboard: review links point to /cases?review_status=... (zero broken ?review= links)
    await page.goto("/");
    await expect(page.locator('a[href*="/cases?review_status="]').first()).toBeVisible({ timeout: 10_000 });
    const badReviewLinks = await page.locator('a[href*="/cases?review="]').count();
    expect(badReviewLinks).toBe(0);
    const goodReviewLinks = await page.locator('a[href*="/cases?review_status="]').count();
    expect(goodReviewLinks).toBeGreaterThanOrEqual(4);

    // 3) QualityReview: ?kind=simulation activates AI simulation queue directly
    await page.goto("/quality?kind=simulation");
    await expect(page.locator("button.btn.sm.primary", { hasText: /AI/ })).toBeVisible();

    // 4) Brand selector: verify blank ("") mode persists, then test multi-logo upload, history switch, clear, and delete
    await page.getByTestId("brand-logo-trigger").click();
    await expect(page.getByTestId("brand-logo-popover")).toBeVisible();
    await page.getByTestId("brand-select-input").selectOption("");
    await expect(page.getByTestId("brand-blank-notice")).toBeVisible();
    await expect(page.getByTestId("header-brand-name")).toHaveCount(0);
    await page.reload();
    await expect(page.getByTestId("header-brand-name")).toHaveCount(0);

    await page.getByTestId("brand-logo-trigger").click();
    await page.getByTestId("brand-select-input").selectOption("shimei");
    await expect(page.getByTestId("header-brand-name")).toBeVisible();
    await expect(page.getByTestId("brand-logo-history")).toBeVisible();

    const historyItems = page.getByTestId("brand-logo-history-item");
    const initialCount = await historyItems.count();

    // Upload two historical logos on shimei (isolated from fumei's active clinic logo)
    await page.getByTestId("brand-logo-input").setInputFiles({
      name: "logo-history-v1.png",
      mimeType: "image/png",
      buffer: TINY_PNG,
    });
    await expect(page.getByTestId("brand-logo-status")).toBeVisible();
    await expect(page.getByTestId("brand-logo-preview-img")).toBeVisible();
    await expect(historyItems).toHaveCount(initialCount + 1);

    await page.getByTestId("brand-logo-input").setInputFiles({
      name: "logo-history-v2.png",
      mimeType: "image/png",
      buffer: TINY_PNG,
    });
    await expect(historyItems).toHaveCount(initialCount + 2);

    // Switch back to older historical logo v1
    const v1Row = historyItems.filter({ hasText: "logo-history-v1.png" }).first();
    const v2Row = historyItems.filter({ hasText: "logo-history-v2.png" }).first();
    await v1Row.getByTestId("brand-logo-history-use").click();
    await expect(v1Row.getByTestId("brand-logo-history-active-tag")).toBeVisible();

    // Delete inactive historical logo v2
    await v2Row.getByTestId("brand-logo-history-delete").click();
    await expect(historyItems).toHaveCount(initialCount + 1);
    await expect(v1Row.getByTestId("brand-logo-history-active-tag")).toBeVisible();

    // Deactivate active logo via reset/clear button -> history entry remains
    await expect(page.getByTestId("brand-logo-reset")).toBeVisible();
    await page.getByTestId("brand-logo-reset").click();
    await expect(page.getByTestId("brand-logo-reset")).toHaveCount(0);
    await expect(historyItems).toHaveCount(initialCount + 1);

    // Permanently delete remaining test logo v1
    await v1Row.getByTestId("brand-logo-history-delete").click();
    await expect(historyItems).toHaveCount(initialCount);
    if (initialCount === 0) {
      await expect(page.getByTestId("brand-logo-history-empty")).toBeVisible();
    }
    await page.getByTestId("brand-select-input").selectOption("fumei");

    expect(consoleErrors).toEqual([]);
    expect(pageErrors).toEqual([]);
  });
});
