"""Browser-automation adapter driving local Ego Lite (ego-browser) for Google Flow.

Hard rules:
- Uses a single-flight lock so concurrent jobs never collide inside Ego Lite.
- Uses an isolated temporary TaskSpace per run and never touches user Space (id 0).
- Auto-approves Flow's in-project credit confirmation without a per-run credit cap
  (per owner instruction 2026-12-29), while strictly halting and falling back to
  manual mode on login walls, CAPTCHAs, payment/upgrade gates, or user takeover.
- Always downloads ``720p Original size`` (never ``4K Upscaled``).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib import parse

GOOGLE_FLOW_AUTO_PROVIDER = "google_flow_auto"
GOOGLE_FLOW_AUTO_MODEL = "google-flow-auto"
GOOGLE_FLOW_HOME_URL = "https://flow.google.com/"
DEFAULT_FLOW_TIMEOUT_SEC = float(os.environ.get("CASE_WORKBENCH_FLOW_AUTO_TIMEOUT_SEC", "360"))
FLOW_EVENT_PREFIX = "FLOW_EVENT:"
FALLBACK_EGO_BIN = Path("/Users/a1234/.local/bin/ego-browser")

_FLOW_BROWSER_LOCK = threading.Lock()


class FlowAutomationFallbackError(RuntimeError):
    """Structured error signaling graceful fallback to manual Google Flow handoff."""

    def __init__(
        self,
        message: str,
        *,
        error_category: str = "flow_ui_changed",
        fallback_url: str | None = None,
        keep_task_space: bool = False,
        credits_quoted: int | None = None,
        task_space_name: str | None = None,
    ) -> None:
        super().__init__(message)
        self.error_category = error_category
        self.fallback_url = fallback_url
        self.keep_task_space = keep_task_space
        self.credits_quoted = credits_quoted
        self.task_space_name = task_space_name


def resolve_ego_browser_bin() -> str | None:
    """Resolve ego-browser executable path without spawning the browser."""
    configured = str(os.environ.get("CASE_WORKBENCH_EGO_BROWSER_BIN") or "").strip()
    if configured:
        p = Path(configured).expanduser()
        return str(p) if p.is_file() and os.access(p, os.X_OK) else None
    found = shutil.which("ego-browser")
    if found:
        return found
    if FALLBACK_EGO_BIN.is_file() and os.access(FALLBACK_EGO_BIN, os.X_OK):
        return str(FALLBACK_EGO_BIN)
    return None


def flow_browser_status() -> dict[str, Any]:
    """Return read-only readiness metadata for Google Flow browser automation."""
    bin_path = resolve_ego_browser_bin()
    ready = bool(bin_path)
    return {
        "provider": GOOGLE_FLOW_AUTO_PROVIDER,
        "ready": ready,
        "status": "ready" if ready else "blocked_missing_browser",
        "reason": "" if ready else "未找到 ego-browser 可执行文件",
        "model": GOOGLE_FLOW_AUTO_MODEL,
        "launch_url": GOOGLE_FLOW_HOME_URL,
        "mode": "browser_automation",
        "api_key_required": False,
        "billing_note": "自动驱动本机已登录 Google Flow（按页面提示扣减会员 credits，不设单次上限；遇登录墙/验证码/付费页自动退回手动）",
        "recommended_models": [GOOGLE_FLOW_AUTO_MODEL],
        "supports_secondary_edit": True,
    }


def _validate_flow_url(url: str | None) -> str | None:
    cleaned = str(url or "").strip()
    if not cleaned:
        return None
    parsed = parse.urlparse(cleaned)
    host = (parsed.hostname or "").lower()
    if parsed.scheme.lower() == "https" and host == "flow.google.com":
        return cleaned
    return None


def _validate_mp4_file(path: Path) -> int:
    if not path.is_file():
        raise FlowAutomationFallbackError(
            "Google Flow 未生成可下载的视频文件，已退回手动模式",
            error_category="generation_failed",
        )
    raw_head = path.read_bytes()[:64]
    size = path.stat().st_size
    if size <= 16:
        raise FlowAutomationFallbackError(
            "Google Flow 下载的视频文件为空或损坏，已退回手动模式",
            error_category="generation_failed",
        )
    if raw_head.lstrip().lower().startswith((b"<!doctype", b"<html")):
        raise FlowAutomationFallbackError(
            "下载内容为 HTML 页面而非 MP4 视频，已退回手动模式",
            error_category="generation_failed",
        )
    return size


def _close_task_space(bin_path: str, space_name: str) -> None:
    script = (
        f"const NAME = {json.dumps(space_name)};\n"
        "try {\n"
        "  const entry = (await listTaskSpaces()).find((s) => s.name === NAME);\n"
        "  if (entry && entry.ownership !== 'agentDelegatedToUser') {\n"
        "    const task = entry.ownership === 'user' ? await claimTaskSpace(NAME) : await useTaskSpace(NAME);\n"
        "    await task.finish({ keep: [] });\n"
        "  }\n"
        "} catch (_) {}\n"
    )
    try:
        subprocess.run(
            [bin_path, "nodejs"],
            input=script,
            text=True,
            capture_output=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def _build_common_js_helpers() -> str:
    return r"""
function emit(obj) {
  const line = JSON.stringify(obj);
  console.log("FLOW_EVENT:" + line);
  if (CFG.eventFilePath && _flowFs) {
    try { _flowFs.appendFileSync(CFG.eventFilePath, line + "\n"); } catch (_) {}
  }
}
async function detectBlocker(page) {
  const url = await page.url();
  if (/accounts\.google\.com/i.test(url)) {
    return { category: "login_required", message: "Google Flow 需要登录，已保留浏览器标签页并退回手动模式" };
  }
  const info = await page.evaluate(() => {
    const text = (document.body?.innerText || "").slice(0, 4000);
    const hasLogin = /sign in to continue|choose an account/i.test(text) && !/All media|New project|What should we create/i.test(text);
    const hasCaptcha = /verify you are human|unusual traffic|complete the captcha/i.test(text)
      || Boolean(document.querySelector('iframe[src*="recaptcha/api2/bframe"], iframe[src*="hcaptcha"]'));
    const dialogs = [...document.querySelectorAll('[role="dialog"], .cdk-overlay-pane')]
      .map(el => (el.innerText || "").trim()).join("\n");
    const hasPayment = /add payment method|enter card details|subscribe to google ai|buy more credits|upgrade your plan|out of credits/i.test(dialogs)
      || (/upgrade to continue|insufficient credits/i.test(text));
    return { hasLogin, hasCaptcha, hasPayment };
  }).catch(() => ({ hasLogin: false, hasCaptcha: false, hasPayment: false }));
  if (info.hasCaptcha) {
    return { category: "captcha_blocked", message: "检测到验证码/人机校验，已保留浏览器标签页并退回手动模式" };
  }
  if (info.hasPayment) {
    return { category: "payment_required", message: "检测到付费/升级/积分不足弹窗，已保留浏览器标签页并退回手动模式" };
  }
  if (info.hasLogin) {
    return { category: "login_required", message: "Google Flow 登录态已失效，已保留浏览器标签页并退回手动模式" };
  }
  return null;
}
function isTakeoverError(err) {
  const msg = String(err?.message || err || "");
  return /user.?control|take.?over|delegated.?to.?user|task.?space.*closed|aborted/i.test(msg);
}
async function hasApproveVisible(page) {
  return page.evaluate(() => {
    const radio = document.querySelector('[role="radio"][aria-label="Approve"]:not([aria-disabled="true"]):not(.read-only)');
    if (radio && radio.getBoundingClientRect().width > 0) return true;
    return [...document.querySelectorAll('button')].some(el => {
      if (el.disabled || el.getAttribute('aria-disabled') === 'true') return false;
      const txt = (el.innerText || "").replace(/\bcheck\b/gi, "").trim();
      return /^Approve$/i.test(txt) && el.getBoundingClientRect().width > 0;
    });
  }).catch(() => false);
}
async function clickApproveIfVisible(page) {
  const radioSel = '[role="radio"][aria-label="Approve"]:not([aria-disabled="true"]):not(.read-only)';
  const hasRadio = await page.evaluate((sel) => {
    const el = document.querySelector(sel);
    return Boolean(el && el.getBoundingClientRect().width > 0);
  }, radioSel).catch(() => false);
  if (hasRadio) {
    try {
      await page.click(radioSel);
      return true;
    } catch (_) {
      return page.evaluate((sel) => {
        const el = document.querySelector(sel);
        if (el) { el.click(); return true; }
        return false;
      }, radioSel).catch(() => false);
    }
  }
  return page.evaluate(() => {
    const btn = [...document.querySelectorAll('button')].find(el => {
      if (el.disabled || el.getAttribute('aria-disabled') === 'true') return false;
      const txt = (el.innerText || "").replace(/\bcheck\b/gi, "").trim();
      return /^Approve$/i.test(txt) && el.getBoundingClientRect().width > 0;
    });
    if (btn) { btn.click(); return true; }
    return false;
  }).catch(() => false);
}
async function download720p(page, outputPath) {
  const dlBtn = 'button[aria-label="Download media"]';
  await page.waitForSelector(dlBtn, { timeout: 20_000 });
  await page.click(dlBtn);
  await page.waitForTimeout(700);
  const dlPromise = page.waitForEvent("download", { timeout: 45_000 });
  await page.click('text="720p"');
  const dl = await dlPromise;
  await dl.saveAs(outputPath);
  return dl.suggestedFilename ? dl.suggestedFilename() : "flow-output.mp4";
}
"""


def _build_generate_script(cfg: dict[str, Any]) -> str:
    return (
        f"const CFG = {json.dumps(cfg, ensure_ascii=False)};\n"
        "const _flowFs = await import('node:fs').catch(() => null);\n"
        + _build_common_js_helpers()
        + r"""
let currentUrl = CFG.homeUrl;
let lastCredits = null;
try {
  emit({ type: "progress", phase: "opening_flow", pct: 12, message: "正在打开 Google Flow" });
  const task = await createTaskSpace(CFG.spaceName);
  const page = task.page("p1");
  await page.goto(CFG.homeUrl);
  await page.waitForTimeout(2500);
  currentUrl = await page.url();

  const blocker0 = await detectBlocker(page);
  if (blocker0) {
    emit({ type: "fallback", error_category: blocker0.category, message: blocker0.message, fallback_url: currentUrl, keep_task_space: true, credits_quoted: null });
    process.exit(0);
  }

  let projectUrl = null;
  if (CFG.refImagePath) {
    emit({ type: "progress", phase: "uploading_ref", pct: 24, message: "正在进入 Animate Image 并上传参考图" });
    const hasQuickTab = await page.evaluate(() =>
      [...document.querySelectorAll('button[role="tab"], button')].some(el => /quick flows/i.test(el.innerText || "") && el.getBoundingClientRect().width > 0)
    );
    if (hasQuickTab) {
      await page.click('button[role="tab"]:has-text("Quick Flows")').catch(() => {});
      await page.waitForTimeout(900);
    }
    const clickedAnimate = await page.evaluate(() => {
      const btn = [...document.querySelectorAll('button')].find(el =>
        /animate image/i.test(el.innerText || "") && el.getBoundingClientRect().width > 0
      );
      if (btn) { btn.click(); return true; }
      return false;
    });
    if (!clickedAnimate) {
      emit({ type: "fallback", error_category: "flow_ui_changed", message: "未找到 Google Flow Quick Flows / Animate Image 入口，已退回手动模式", fallback_url: await page.url(), keep_task_space: false, credits_quoted: null });
      process.exit(0);
    }
    await page.waitForTimeout(1800);
    const chooserBtn = 'button:has-text("Add your image")';
    const hasBtn = await page.evaluate(() =>
      [...document.querySelectorAll('button, [role="button"]')].some(el => /add your image/i.test(el.innerText || "") && el.getBoundingClientRect().width > 0)
    );
    if (!hasBtn) {
      emit({ type: "fallback", error_category: "flow_ui_changed", message: "未找到 Google Flow 上传参考图入口，已退回手动模式", fallback_url: await page.url(), keep_task_space: false, credits_quoted: null });
      process.exit(0);
    }
    const chooserPromise = page.waitForFileChooser({ timeout: 15_000 });
    await page.click(chooserBtn);
    const chooser = await chooserPromise;
    await chooser.setFiles(CFG.refImagePath);
    await page.waitForTimeout(1500);
  } else {
    emit({ type: "progress", phase: "uploading_ref", pct: 24, message: "正在填写提示词" });
  }

  const editSel = '[contenteditable="true"], textarea';
  await page.waitForSelector(editSel, { timeout: 15_000 });
  await page.click(editSel);
  await page.waitForTimeout(300);
  await page.keyboard.insertText(CFG.prompt);
  await page.waitForTimeout(500);
  await page.click('button[aria-label="Start generation"]');
  await page.waitForTimeout(3500);
  currentUrl = await page.url();

  const mProj = currentUrl.match(/https:\/\/flow\.google\.com\/project\/[^/?#]+/);
  if (mProj) projectUrl = mProj[0];

  emit({ type: "progress", phase: "approving_credits", pct: 35, message: "正在等待 Flow 报价与确认" });
  const loopStartedAt = Date.now();
  const deadline = loopStartedAt + CFG.timeoutMs;
  let approved = false;
  let approvedAt = 0;
  let sawSummary = false;
  let checkedMediaAt = loopStartedAt;

  while (Date.now() < deadline) {
    const blocker = await detectBlocker(page);
    if (blocker) {
      emit({ type: "fallback", error_category: blocker.category, message: blocker.message, fallback_url: await page.url(), keep_task_space: true, credits_quoted: lastCredits });
      process.exit(0);
    }
    currentUrl = await page.url();
    const pm = currentUrl.match(/https:\/\/flow\.google\.com\/project\/[^/?#]+/);
    if (pm) projectUrl = pm[0];

    const state = await page.evaluate(() => {
      const body = document.body?.innerText || "";
      const creditMatch = body.match(/costing\s+(\d+)\s+credits?/i);
      const hasSummary = /Summary\s*·\s*\d+\s*video/i.test(body);
      const hasError = /couldn['’]t generate|generation failed|something went wrong|model_overloaded|由于未及时确认|视频生成已取消|生成失败/i.test(body);
      const thumbCount = document.querySelectorAll('img[alt="Generated video thumbnail"]').length;
      return {
        credits: creditMatch ? Number(creditMatch[1]) : null,
        hasSummary,
        hasError,
        thumbCount,
      };
    });
    const hasApprove = !approved && (await hasApproveVisible(page));

    if (state.credits !== null) lastCredits = state.credits;
    if (state.hasError) {
      emit({ type: "fallback", error_category: "generation_failed", message: "Google Flow 页面提示生成失败或已取消，已退回手动模式", fallback_url: currentUrl, keep_task_space: false, credits_quoted: lastCredits });
      process.exit(0);
    }
    if (hasApprove && !approved) {
      const clicked = await clickApproveIfVisible(page);
      if (clicked) {
        approved = true;
        approvedAt = Date.now();
        emit({ type: "progress", phase: "generating", pct: 45, message: lastCredits !== null ? `已自动确认 ${lastCredits} credits，生成中` : "已自动确认生成，等待出片" });
      }
      await page.waitForTimeout(4000);
      continue;
    }
    if (state.hasSummary) sawSummary = true;
    if (state.thumbCount > 0 && /\/project\/[^/]+$/.test(currentUrl.replace(/\/$/, ""))) {
      break;
    }
    const readyToCheckMedia =
      (sawSummary && Date.now() - checkedMediaAt > 15_000) ||
      (approved && Date.now() - approvedAt > 50_000 && Date.now() - checkedMediaAt > 25_000) ||
      (!approved && Date.now() - loopStartedAt > 75_000 && Date.now() - checkedMediaAt > 25_000);
    if (projectUrl && readyToCheckMedia) {
      checkedMediaAt = Date.now();
      const targetAllMedia = projectUrl;
      const savedChatUrl = currentUrl;
      if (savedChatUrl.replace(/\/$/, "") !== targetAllMedia) {
        await page.goto(targetAllMedia);
        await page.waitForTimeout(2500);
        const countNow = await page.evaluate(() => document.querySelectorAll('img[alt="Generated video thumbnail"]').length);
        if (countNow > 0) {
          currentUrl = await page.url();
          break;
        }
        if (/\/chat\/[0-9a-f-]{8,}/i.test(savedChatUrl)) {
          await page.goto(savedChatUrl);
          await page.waitForTimeout(1500);
        }
      }
    }
    emit({ type: "progress", phase: "generating", pct: approved ? 65 : 50, message: "Google Flow 正在生成视频" });
    await page.waitForTimeout(approved ? 8000 : 3000);
  }

  if (projectUrl && (await page.url()).replace(/\/$/, "") !== projectUrl) {
    await page.goto(projectUrl);
    await page.waitForTimeout(2500);
  }
  const hasThumb = await page.evaluate(() => {
    const img = document.querySelector('img[alt="Generated video thumbnail"]');
    if (!img) return false;
    img.click();
    return true;
  });
  if (!hasThumb) {
    emit({ type: "fallback", error_category: "timeout", message: "等待 Google Flow 视频生成超时，未在媒体库发现成片，已退回手动模式", fallback_url: projectUrl || currentUrl, keep_task_space: false, credits_quoted: lastCredits });
    process.exit(0);
  }

  emit({ type: "progress", phase: "downloading", pct: 86, message: "正在打开详情页并下载 720p 原尺寸 MP4" });
  await page.waitForSelector('button[aria-label="Download media"]', { timeout: 20_000 });
  const editUrl = await page.url();
  const suggestedFilename = await download720p(page, CFG.outputPath);
  emit({
    type: "result",
    edit_url: editUrl,
    project_url: projectUrl,
    credits_quoted: lastCredits,
    suggested_filename: suggestedFilename,
  });
} catch (err) {
  const cat = isTakeoverError(err) ? "user_takeover" : "flow_ui_changed";
  emit({
    type: "fallback",
    error_category: cat,
    message: cat === "user_takeover" ? "检测到你已接管浏览器任务空间，自动化已安全暂停" : ("Google Flow 自动执行异常：" + String(err?.message || err).slice(0, 240)),
    fallback_url: currentUrl,
    keep_task_space: cat === "user_takeover",
    credits_quoted: lastCredits,
  });
}
"""
    )


def _build_secondary_edit_script(cfg: dict[str, Any]) -> str:
    return (
        f"const CFG = {json.dumps(cfg, ensure_ascii=False)};\n"
        "const _flowFs = await import('node:fs').catch(() => null);\n"
        + _build_common_js_helpers()
        + r"""
let currentUrl = CFG.editUrl;
let lastCredits = null;
try {
  emit({ type: "progress", phase: "opening_flow", pct: 15, message: "正在打开 Google Flow 视频编辑页" });
  const task = await createTaskSpace(CFG.spaceName);
  const page = task.page("p1");
  await page.goto(CFG.editUrl);
  await page.waitForTimeout(3000);
  currentUrl = await page.url();

  const blocker0 = await detectBlocker(page);
  if (blocker0) {
    emit({ type: "fallback", error_category: blocker0.category, message: blocker0.message, fallback_url: currentUrl, keep_task_space: true, credits_quoted: null });
    process.exit(0);
  }

  const beforeThumbs = await page.evaluate(() =>
    [...document.querySelectorAll('img[alt="Generated video thumbnail"]')].map(img => img.src || "")
  );

  emit({ type: "progress", phase: "uploading_ref", pct: 30, message: "正在提交二次修改提示词" });
  const editSel = '[contenteditable="true"], textarea';
  await page.waitForSelector(editSel, { timeout: 15_000 });
  await page.click(editSel);
  await page.waitForTimeout(300);
  await page.keyboard.insertText(CFG.editPrompt);
  await page.waitForTimeout(400);
  await page.click('button[aria-label="Start generation"]');
  await page.waitForTimeout(4000);

  emit({ type: "progress", phase: "generating", pct: 50, message: "Google Flow 正在生成二次修改版本" });
  const deadline = Date.now() + CFG.timeoutMs;
  let newThumbIndex = -1;
  while (Date.now() < deadline) {
    const blocker = await detectBlocker(page);
    if (blocker) {
      emit({ type: "fallback", error_category: blocker.category, message: blocker.message, fallback_url: await page.url(), keep_task_space: true, credits_quoted: lastCredits });
      process.exit(0);
    }
    const state = await page.evaluate((prevSrcs) => {
      const body = document.body?.innerText || "";
      const creditMatch = body.match(/costing\s+(\d+)\s+credits?/i);
      const hasError = /couldn['’]t generate|generation failed|something went wrong|model_overloaded|由于未及时确认|视频生成已取消|生成失败/i.test(body);
      const imgs = [...document.querySelectorAll('img[alt="Generated video thumbnail"]')];
      const srcs = imgs.map(i => i.src || "");
      let newIdx = -1;
      for (let i = srcs.length - 1; i >= 0; i--) {
        if (srcs[i] && !prevSrcs.includes(srcs[i])) {
          newIdx = i;
          break;
        }
      }
      return {
        credits: creditMatch ? Number(creditMatch[1]) : null,
        hasError,
        newIdx,
      };
    }, beforeThumbs);
    const hasApprove = await hasApproveVisible(page);
    if (state.credits !== null) lastCredits = state.credits;
    if (state.hasError) {
      emit({ type: "fallback", error_category: "generation_failed", message: "Google Flow 二次修改失败或已取消，已保留原视频", fallback_url: currentUrl, keep_task_space: false, credits_quoted: lastCredits });
      process.exit(0);
    }
    if (hasApprove) {
      await clickApproveIfVisible(page);
      await page.waitForTimeout(4000);
      continue;
    }
    if (state.newIdx >= 0) {
      newThumbIndex = state.newIdx;
      break;
    }
    emit({ type: "progress", phase: "generating", pct: 68, message: "等待 Google Flow 二次修改完成" });
    await page.waitForTimeout(8000);
  }

  if (newThumbIndex < 0) {
    emit({ type: "fallback", error_category: "timeout", message: "等待 Google Flow 二次修改超时，已保留原视频", fallback_url: currentUrl, keep_task_space: false, credits_quoted: lastCredits });
    process.exit(0);
  }

  await page.evaluate((idx) => {
    const imgs = [...document.querySelectorAll('img[alt="Generated video thumbnail"]')];
    if (imgs[idx]) imgs[idx].click();
  }, newThumbIndex);
  await page.waitForTimeout(1200);

  emit({ type: "progress", phase: "downloading", pct: 88, message: "正在下载二次修改版 720p MP4" });
  const suggestedFilename = await download720p(page, CFG.outputPath);
  emit({
    type: "result",
    edit_url: await page.url(),
    project_url: null,
    credits_quoted: lastCredits,
    suggested_filename: suggestedFilename,
  });
} catch (err) {
  const cat = isTakeoverError(err) ? "user_takeover" : "flow_ui_changed";
  emit({
    type: "fallback",
    error_category: cat,
    message: cat === "user_takeover" ? "检测到你已接管浏览器任务空间，自动二改已安全暂停" : ("Google Flow 自动二改异常：" + String(err?.message || err).slice(0, 240)),
    fallback_url: currentUrl,
    keep_task_space: cat === "user_takeover",
    credits_quoted: lastCredits,
  });
}
"""
    )


def _run_ego_script(
    script: str,
    *,
    space_name: str,
    event_file_path: Path | None = None,
    on_progress: Callable[[str, int, str], None] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
    timeout_sec: float = DEFAULT_FLOW_TIMEOUT_SEC,
) -> dict[str, Any]:
    bin_path = resolve_ego_browser_bin()
    if not bin_path:
        raise FlowAutomationFallbackError(
            "未找到本机 ego-browser 可执行文件，已退回手动模式",
            error_category="browser_unavailable",
            fallback_url=GOOGLE_FLOW_HOME_URL,
        )

    keep_task_space = False
    result_event: dict[str, Any] | None = None
    fallback_event: dict[str, Any] | None = None
    stderr_lines: list[str] = []
    event_lock = threading.Lock()
    seen_event_lines = 0

    def _handle_event_dict(evt: dict[str, Any]) -> None:
        nonlocal fallback_event, keep_task_space, result_event
        etype = evt.get("type")
        if etype == "progress" and on_progress:
            on_progress(
                str(evt.get("phase") or "running"),
                int(evt.get("pct") or 50),
                str(evt.get("message") or ""),
            )
        elif etype == "fallback":
            with event_lock:
                fallback_event = evt
                keep_task_space = bool(evt.get("keep_task_space"))
        elif etype == "result":
            with event_lock:
                result_event = evt

    def _poll_event_file() -> None:
        nonlocal seen_event_lines
        if not event_file_path or not event_file_path.is_file():
            return
        try:
            lines = event_file_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return
        while seen_event_lines < len(lines):
            raw = lines[seen_event_lines].strip()
            seen_event_lines += 1
            if not raw:
                continue
            try:
                _handle_event_dict(json.loads(raw))
            except json.JSONDecodeError:
                pass

    proc = subprocess.Popen(
        [bin_path, "nodejs"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )

    def _drain_stderr() -> None:
        assert proc.stderr is not None
        for line in proc.stderr:
            stderr_lines.append(line.rstrip())
            if len(stderr_lines) > 50:
                stderr_lines.pop(0)

    stdout_lines: list[str] = []

    def _drain_stdout() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            stdout_lines.append(line)

    stderr_thread = threading.Thread(target=_drain_stderr, daemon=True)
    stdout_thread = threading.Thread(target=_drain_stdout, daemon=True)
    stderr_thread.start()
    stdout_thread.start()

    try:
        assert proc.stdin is not None
        proc.stdin.write(script)
        proc.stdin.close()

        started = time.monotonic()
        while proc.poll() is None:
            _poll_event_file()
            if is_cancelled and is_cancelled():
                proc.terminate()
                raise FlowAutomationFallbackError(
                    "任务已取消",
                    error_category="user_takeover",
                    keep_task_space=False,
                    task_space_name=space_name,
                )
            if time.monotonic() - started > timeout_sec:
                proc.terminate()
                raise FlowAutomationFallbackError(
                    f"Google Flow 自动执行超过 {int(timeout_sec)} 秒，已退回手动模式",
                    error_category="timeout",
                    fallback_url=GOOGLE_FLOW_HOME_URL,
                    keep_task_space=False,
                    task_space_name=space_name,
                )
            time.sleep(0.5)

        stdout_thread.join(timeout=5)
        stderr_thread.join(timeout=2)
        _poll_event_file()

        # Also parse stdout FLOW_EVENT lines (supports stubs that only log to stdout).
        if result_event is None and fallback_event is None:
            for raw_line in stdout_lines:
                line = raw_line.strip()
                if not line.startswith(FLOW_EVENT_PREFIX):
                    continue
                try:
                    _handle_event_dict(json.loads(line[len(FLOW_EVENT_PREFIX) :]))
                except json.JSONDecodeError:
                    continue

        if fallback_event is not None:
            raise FlowAutomationFallbackError(
                str(fallback_event.get("message") or "Google Flow 自动执行失败，已退回手动模式"),
                error_category=str(fallback_event.get("error_category") or "flow_ui_changed"),
                fallback_url=_validate_flow_url(fallback_event.get("fallback_url")),
                keep_task_space=bool(fallback_event.get("keep_task_space")),
                credits_quoted=fallback_event.get("credits_quoted"),
                task_space_name=space_name,
            )

        if result_event is None:
            detail = " | ".join(stderr_lines[-3:]) if stderr_lines else f"exit={proc.returncode}"
            raise FlowAutomationFallbackError(
                f"Google Flow 自动化未返回成片结果（{detail[:200]}），已退回手动模式",
                error_category="flow_ui_changed",
                fallback_url=GOOGLE_FLOW_HOME_URL,
                keep_task_space=False,
                task_space_name=space_name,
            )
        return result_event
    finally:
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except (OSError, subprocess.SubprocessError):
                try:
                    proc.kill()
                except OSError:
                    pass
        if event_file_path:
            try:
                event_file_path.unlink(missing_ok=True)
            except OSError:
                pass
        if not keep_task_space:
            _close_task_space(bin_path, space_name)


def run_flow_generate(
    *,
    run_id: int,
    prompt: str,
    reference_image_path: Path | None,
    output_path: Path,
    on_progress: Callable[[str, int, str], None] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
    timeout_sec: float = DEFAULT_FLOW_TIMEOUT_SEC,
) -> dict[str, Any]:
    """Run initial Google Flow generation inside the single-flight browser lock."""
    space_name = f"cw-flow-gen-{run_id}-{int(time.time())}"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if on_progress:
        on_progress("queued", 8, "等待本机浏览器通道空闲")
    with _FLOW_BROWSER_LOCK:
        event_file = Path(tempfile.gettempdir()) / f"{space_name}.events.jsonl"
        cfg = {
            "spaceName": space_name,
            "homeUrl": GOOGLE_FLOW_HOME_URL,
            "prompt": prompt,
            "refImagePath": str(reference_image_path.resolve()) if reference_image_path else None,
            "outputPath": str(output_path.resolve()),
            "eventFilePath": str(event_file),
            "timeoutMs": int(max(30.0, timeout_sec - 25.0) * 1000),
        }
        evt = _run_ego_script(
            _build_generate_script(cfg),
            space_name=space_name,
            event_file_path=event_file,
            on_progress=on_progress,
            is_cancelled=is_cancelled,
            timeout_sec=timeout_sec,
        )
        size = _validate_mp4_file(output_path)
        return {
            "edit_url": _validate_flow_url(evt.get("edit_url")),
            "project_url": _validate_flow_url(evt.get("project_url")),
            "credits_quoted": evt.get("credits_quoted"),
            "suggested_filename": evt.get("suggested_filename") or output_path.name,
            "video_path": str(output_path),
            "video_bytes": size,
            "task_space_name": space_name,
        }


def run_flow_secondary_edit(
    *,
    run_id: int,
    revision: int,
    edit_url: str,
    edit_prompt: str,
    output_path: Path,
    on_progress: Callable[[str, int, str], None] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
    timeout_sec: float = DEFAULT_FLOW_TIMEOUT_SEC,
) -> dict[str, Any]:
    """Run secondary edit on an existing Flow /edit/ URL inside the single-flight lock."""
    valid_edit_url = _validate_flow_url(edit_url)
    if not valid_edit_url or "/edit/" not in valid_edit_url:
        raise FlowAutomationFallbackError(
            "缺少有效的 Google Flow /edit/ 链接，请先生成或粘贴保存编辑链接",
            error_category="flow_ui_changed",
            fallback_url=GOOGLE_FLOW_HOME_URL,
        )
    space_name = f"cw-flow-edit-{run_id}-v{revision}-{int(time.time())}"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if on_progress:
        on_progress("queued", 8, "等待本机浏览器通道空闲")
    with _FLOW_BROWSER_LOCK:
        event_file = Path(tempfile.gettempdir()) / f"{space_name}.events.jsonl"
        cfg = {
            "spaceName": space_name,
            "editUrl": valid_edit_url,
            "editPrompt": edit_prompt,
            "outputPath": str(output_path.resolve()),
            "eventFilePath": str(event_file),
            "timeoutMs": int(max(30.0, timeout_sec - 25.0) * 1000),
        }
        evt = _run_ego_script(
            _build_secondary_edit_script(cfg),
            space_name=space_name,
            event_file_path=event_file,
            on_progress=on_progress,
            is_cancelled=is_cancelled,
            timeout_sec=timeout_sec,
        )
        size = _validate_mp4_file(output_path)
        return {
            "edit_url": _validate_flow_url(evt.get("edit_url")) or valid_edit_url,
            "project_url": _validate_flow_url(evt.get("project_url")),
            "credits_quoted": evt.get("credits_quoted"),
            "suggested_filename": evt.get("suggested_filename") or output_path.name,
            "video_path": str(output_path),
            "video_bytes": size,
            "task_space_name": space_name,
        }
