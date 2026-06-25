# -*- coding: utf-8 -*-
"""
csdn_publisher.py  –  Automate blog post publishing to CSDN via Playwright

Prerequisites:
  pip install playwright
  playwright install chromium

  Start Chrome with remote debugging BEFORE running this script:
    "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe"
        --remote-debugging-port=9222
        --user-data-dir="C:\\temp\\chrome_csdn"

  Log in to CSDN manually in that Chrome window, then run:
    python csdn_publisher.py <posts_dir>
    python csdn_publisher.py <posts_dir> --one 2019/07/some-slug
    python csdn_publisher.py <posts_dir> --dry-run   # fill form but don't publish
"""

import os
import re
import sys
import json
import time
import random
import logging
import argparse
import tempfile
from pathlib import Path
from playwright.sync_api import sync_playwright, Page

# ══════════════════════════════════════════════════════════════════════════════
# Logging
# ══════════════════════════════════════════════════════════════════════════════

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s  %(levelname)-8s  %(message)s',
    datefmt='%H:%M:%S',
)
log = logging.getLogger('csdn_publisher')

# ══════════════════════════════════════════════════════════════════════════════
# Constants
# ══════════════════════════════════════════════════════════════════════════════

CDP_URL        = 'http://localhost:9222'
EDITOR_URL     = 'https://editor.csdn.net/md/?not_checkout=1&spm=1015.2103.3001.8066'
PROGRESS_FILE  = Path(__file__).parent / 'csdn_progress.json'
UPLOAD_TIMEOUT = 20_000   # ms – per image upload
PAGE_TIMEOUT   = 30_000   # ms – page navigation / element waits

# ══════════════════════════════════════════════════════════════════════════════
# Progress tracking
# ══════════════════════════════════════════════════════════════════════════════

def load_progress() -> set:
    if PROGRESS_FILE.exists():
        data = json.loads(PROGRESS_FILE.read_text(encoding='utf-8'))
        return set(data.get('done', []))
    return set()


def save_progress(done: set) -> None:
    PROGRESS_FILE.write_text(
        json.dumps({'done': sorted(done)}, ensure_ascii=False, indent=2),
        encoding='utf-8',
    )


# ══════════════════════════════════════════════════════════════════════════════
# Editor helpers
# ══════════════════════════════════════════════════════════════════════════════

def new_article(page: Page) -> None:
    """Open a fresh new-article page, dismissing any restore-draft dialog."""
    page.goto(EDITOR_URL, wait_until='domcontentloaded', timeout=PAGE_TIMEOUT)
    time.sleep(5)
    # Dismiss any modal that might be blocking the editor (restore-draft, session warnings, etc.)
    page.evaluate('''() => {
        const btns = Array.from(document.querySelectorAll("button"));
        // Dismiss "restore draft?" or similar cancel/close buttons
        const cancel = btns.find(b => b.textContent.trim() === "取消" && b.offsetParent !== null);
        if (cancel) cancel.click();
        // Also dismiss any el-message-box
        const msgClose = document.querySelector(".el-message-box__headerbtn");
        if (msgClose && msgClose.offsetParent) msgClose.click();
    }''')
    time.sleep(0.5)
    # Wait until the editor is actually interactive
    for _ in range(6):
        ready = page.evaluate('''() => {
            var ed = document.querySelector(".editor__inner");
            var blocking = document.querySelector(".el-message-box");
            return !!(ed && ed.offsetParent) && !(blocking && blocking.offsetParent);
        }''')
        if ready:
            break
        time.sleep(1)
    log.debug('Opened editor')


def set_title(page: Page, title: str) -> None:
    """Set the article title using JS (input may be aria-hidden)."""
    page.evaluate('''(title) => {
        const el = document.querySelector(".article-bar__title--input");
        if (!el) return;
        const nativeSetter = Object.getOwnPropertyDescriptor(
            window.HTMLInputElement.prototype, "value"
        ).set;
        nativeSetter.call(el, title);
        el.dispatchEvent(new Event("input",  {bubbles: true}));
        el.dispatchEvent(new Event("change", {bubbles: true}));
    }''', title)
    time.sleep(0.3)
    log.debug('Title set: %s', title)


def _clipboard_set_image(img_path: Path) -> bool:
    """
    Copy an image file to the Windows clipboard using PowerShell.
    Returns True on success.
    """
    import subprocess
    abs_path = str(img_path.resolve())
    ps = (
        'Add-Type -AssemblyName System.Windows.Forms; '
        'Add-Type -AssemblyName System.Drawing; '
        f'[System.Windows.Forms.Clipboard]::SetImage('
        f'[System.Drawing.Image]::FromFile(\'{abs_path}\'))'
    )
    try:
        r = subprocess.run(
            ['powershell', '-NoProfile', '-Command', ps],
            capture_output=True, timeout=8,
        )
        return r.returncode == 0
    except Exception as e:
        log.warning('  Clipboard set failed: %s', e)
        return False


def upload_image(page: Page, img_path: Path):
    """
    Upload image by pasting from the Windows clipboard (Ctrl+V).
    Captures the CDN URL by reading the editor's text after paste — avoids
    network-response CancelledError on page auto-navigation and floating-toolbar
    interception issues.
    Returns the CSDN CDN URL string, or None on failure.
    """
    CDN_PATTERN = r'https?://i-blog\.csdnimg\.cn/[^\s)"\\]+'

    def _editor_cdn_urls() -> list:
        try:
            return page.evaluate('''(pat) => {
                var ed = document.querySelector(".editor__inner");
                if (!ed) return [];
                var text = ed.textContent || ed.innerText || "";
                var re = new RegExp(pat, "g");
                return text.match(re) || [];
            }''', CDN_PATTERN) or []
        except Exception:
            return []

    for attempt in range(2):
        if not _clipboard_set_image(img_path):
            log.warning('  Clipboard copy failed: %s', img_path.name)
            return None

        # Snapshot CDN URLs already in editor so we can detect the NEW one after paste
        before = set(_editor_cdn_urls())

        # Focus editor via JS (avoids bubble-tool interception) and paste
        try:
            page.evaluate('''() => {
                var ed = document.querySelector(".editor__inner");
                if (ed) { ed.focus(); }
            }''')
        except Exception:
            time.sleep(2)
            continue

        time.sleep(0.4 if attempt == 0 else 0.8)
        page.keyboard.press('Control+V')

        # Poll editor content until a new CDN URL appears (max 20 s)
        deadline = time.time() + UPLOAD_TIMEOUT / 1000
        while time.time() < deadline:
            time.sleep(0.5)
            new_urls = [u for u in _editor_cdn_urls() if u not in before]
            if new_urls:
                log.debug('  Pasted %s -> %s', img_path.name, new_urls[0])
                return new_urls[0]

        if attempt == 0:
            log.debug('  Retrying paste upload: %s', img_path.name)
            time.sleep(2)

    log.warning('  Paste upload failed: %s', img_path.name)
    return None


def _editor_focus(page: Page) -> None:
    """Focus the markdown editor via JS (avoids floating-toolbar interception)."""
    try:
        page.evaluate('''() => {
            var ed = document.querySelector(".editor__inner");
            if (ed) ed.focus();
        }''')
    except Exception:
        pass


def paste_text_to_editor(page: Page, text: str) -> None:
    """
    Paste markdown text into the editor via the Windows clipboard.
    Uses .NET ReadAllText with explicit UTF-8 to avoid PowerShell encoding issues.
    """
    import subprocess
    tmp = tempfile.NamedTemporaryFile(
        suffix='.txt', delete=False, mode='w', encoding='utf-8'
    )
    tmp.write(text)
    tmp.close()
    tmp_path = tmp.name.replace('\\', '\\\\')
    try:
        ps = (
            'Add-Type -AssemblyName System.Windows.Forms; '
            f'[System.Windows.Forms.Clipboard]::SetText('
            f'[System.IO.File]::ReadAllText(\'{tmp_path}\', '
            f'[System.Text.Encoding]::UTF8))'
        )
        subprocess.run(['powershell', '-NoProfile', '-Command', ps],
                       capture_output=True, timeout=8)
    finally:
        os.unlink(tmp.name)

    _editor_focus(page)
    time.sleep(0.2)
    page.keyboard.press('Control+V')
    time.sleep(0.3)


def paste_image_to_editor(page: Page, img_path: Path) -> bool:
    """
    Paste an image into the editor via clipboard.
    CSDN's editor auto-uploads it to CDN and inserts the markdown image ref.
    Returns True if the paste triggered an upload (CDN URL appeared in editor).
    """
    if not _clipboard_set_image(img_path):
        log.warning('  Clipboard copy failed: %s', img_path.name)
        return False

    CDN_PATTERN = r'https?://i-blog\.csdnimg\.cn/[^\s)"\\]+'

    def _cdn_urls():
        try:
            return set(page.evaluate('''(pat) => {
                var ed = document.querySelector(".editor__inner");
                if (!ed) return [];
                var re = new RegExp(pat, "g");
                return (ed.textContent || "").match(re) || [];
            }''', CDN_PATTERN) or [])
        except Exception:
            return set()

    before = _cdn_urls()
    _editor_focus(page)
    time.sleep(0.4)
    page.keyboard.press('Control+V')

    # Wait up to 20s for a new CDN URL to appear in editor text
    deadline = time.time() + UPLOAD_TIMEOUT / 1000
    while time.time() < deadline:
        time.sleep(0.5)
        if _cdn_urls() - before:
            return True

    # Retry once
    log.debug('  Retrying image paste: %s', img_path.name)
    time.sleep(1.5)
    if not _clipboard_set_image(img_path):
        return False
    before2 = _cdn_urls()
    _editor_focus(page)
    time.sleep(0.6)
    page.keyboard.press('Control+V')
    deadline2 = time.time() + UPLOAD_TIMEOUT / 1000
    while time.time() < deadline2:
        time.sleep(0.5)
        if _cdn_urls() - before2:
            return True

    log.warning('  Image paste upload failed: %s', img_path.name)
    return False


def build_content_segments(post_dir: Path) -> list:
    """
    Build ordered list of (type, content) segments from pre-split content files.

    Order: cover.png first, then content_01.md / content_02.png / ... in sorted order.

      ('image', Path)  — paste this image file
      ('text',  str)   — paste this markdown text
    """
    segments = []

    cover = post_dir / 'cover.png'
    if cover.exists():
        segments.append(('image', cover))

    img_exts = {'.png', '.jpg', '.jpeg', '.gif', '.webp'}
    content_files = sorted(post_dir.glob('content_*'))
    for f in content_files:
        if f.suffix.lower() in img_exts:
            segments.append(('image', f))
        elif f.suffix.lower() == '.md':
            text = f.read_text(encoding='utf-8').strip()
            if text:
                segments.append(('text', text))

    return segments


# ══════════════════════════════════════════════════════════════════════════════
# Publish dialog helpers
# ══════════════════════════════════════════════════════════════════════════════

def open_publish_dialog(page: Page) -> None:
    page.locator('.btn-publish').click()
    time.sleep(2)
    log.debug('Publish dialog opened')


def set_abstract(page: Page, abstract: str) -> None:
    ta = page.locator('textarea.el-textarea__inner')
    ta.wait_for(timeout=5_000)
    ta.click()
    page.keyboard.press('Control+a')
    ta.fill(abstract[:256])   # CSDN limits abstract to 256 chars
    log.debug('Abstract set')


def set_category(page: Page, category: str) -> None:
    """
    Select a 分类专栏 in the publish dialog.

    Flow:
      1. Click the button that contains "分类专栏" to open the modal
         (.tag__options-content / .tag__option-box items)
      2. Find input.tag__option-chk whose value matches category
         (category.md uses "/" but CSDN uses "&" — both are normalized)
      3. Click button.modal__close-button to close the modal
    """
    # Step 1: open the column selection modal
    opened = page.evaluate('''() => {
        var btns = Array.from(document.querySelectorAll("button, span"));
        var btn = btns.find(function(b) {
            return b.offsetParent !== null &&
                   b.textContent.trim().indexOf("分类专栏") >= 0;
        });
        if (btn) { btn.click(); return btn.textContent.trim(); }
        return null;
    }''')

    if not opened:
        log.warning('Category: "分类专栏" button not found')
        return

    log.debug('Category: opened via "%s"', opened)
    time.sleep(1.5)

    # Step 2: match by value attribute; normalize "/" and "&" as equivalent
    result = page.evaluate('''(cat) => {
        function norm(s) {
            // treat "/" and "&" as the same separator; lowercase; trim spaces
            return s.replace(/\s*[\/&]\s*/g, " & ").trim().toLowerCase();
        }
        var catNorm = norm(cat);

        var inputs = Array.from(document.querySelectorAll("input.tag__option-chk"));

        // 1. Exact match after normalization
        for (var i = 0; i < inputs.length; i++) {
            var inp = inputs[i];
            if (norm(inp.value) === catNorm) {
                if (!inp.checked) {
                    var lbl = inp.closest("label") || inp.parentElement;
                    if (lbl) lbl.click(); else inp.click();
                }
                return inp.value;
            }
        }

        // 2. Fuzzy: most keyword words in common
        var catWords = catNorm.split(/\s+/).filter(function(w) {
            return w.length > 1 && w !== "&";
        });
        var best = null, bestScore = 0;
        inputs.forEach(function(inp) {
            var valNorm = norm(inp.value);
            var score = catWords.filter(function(w) {
                return valNorm.indexOf(w) >= 0;
            }).length;
            if (score > bestScore) { bestScore = score; best = inp; }
        });
        if (best && bestScore > 0) {
            if (!best.checked) {
                var lbl2 = best.closest("label") || best.parentElement;
                if (lbl2) lbl2.click(); else best.click();
            }
            return best.value + " (fuzzy)";
        }
        return null;
    }''', category.strip())

    if result:
        log.info('  Category: "%s"', result)
    else:
        log.warning('  Category: no match for %r', category)

    time.sleep(0.8)

    # Step 3: close the column modal — scope to .tag__options-content to avoid
    # accidentally clicking the main publish dialog's own close button.
    page.evaluate('''() => {
        var container = document.querySelector(".tag__options-content");
        if (container) {
            var btn = container.querySelector("button.modal__close-button");
            if (btn) { btn.click(); return; }
        }
        // Fallback: the button with aria-label="关闭" inside the column modal header
        var txt = document.querySelector(".tag__options-txt");
        if (txt) {
            var btn2 = txt.querySelector("button");
            if (btn2) btn2.click();
        }
    }''')
    time.sleep(0.5)


def set_article_type_original(page: Page) -> None:
    """Select 原创 for article type (radio button group)."""
    page.evaluate('''() => {
        var inp = document.getElementById("original")
                || document.querySelector("input[value='original']");
        if (inp && !inp.checked) {
            var label = document.querySelector("label[for='" + inp.id + "']")
                     || inp.closest("label")
                     || inp.parentElement;
            if (label) label.click(); else inp.click();
        }
    }''')
    time.sleep(0.2)
    log.debug('Article type: 原创')


def set_creation_statement(page: Page, text: str = '部分内容由AI辅助生成') -> None:
    """
    Select 创作声明 dropdown in the publish dialog.
    Options: 无声明 / 部分内容由AI辅助生成 / 内容来源网络，进行整合/再创作 / 个人观点，仅供参考
    Vue moves the dropdown list into a global el-popper after click.
    """
    # Click the dropdown trigger — try multiple selectors
    page.evaluate('''() => {
        // Try the el-select wrapper or its inner input near 创作声明
        var sel = document.querySelector(".creation-statement-select")
               || document.querySelector("[class*='creation-statement']");
        if (sel) {
            var inp = sel.querySelector(".el-input__inner, .el-select__input, input");
            if (inp) { inp.click(); return; }
            sel.click();
            return;
        }
        // Fallback: find the el-input containing current value "无声明"
        var inputs = Array.from(document.querySelectorAll(".el-input__inner"));
        var inp2 = inputs.find(function(i) {
            return i.offsetParent !== null && i.value === "无声明";
        });
        if (inp2) inp2.click();
    }''')
    time.sleep(1.2)   # wait for el-popper to render

    # Search ALL visible li elements globally (Vue teleports the list outside the dialog)
    result = page.evaluate('''(text) => {
        var lis = Array.from(document.querySelectorAll("li"));
        for (var i = 0; i < lis.length; i++) {
            var li = lis[i];
            if (li.offsetParent !== null && li.textContent.trim() === text) {
                li.click();
                return true;
            }
        }
        return false;
    }''', text)

    time.sleep(0.5)
    if result:
        log.info('  创作声明: %s', text)
    else:
        log.warning('  创作声明 option not found: %r', text)


def add_tags(page: Page, keywords: list, max_tags: int = 7) -> None:
    """
    Search CSDN's tag library and select up to max_tags matching tags.
    Keywords come from cover_keywords.md (lines 2+; line 1 is the article title).

    Flow:
      1. Click "+ 添加文章标签" to open the tag sub-panel
      2. For each keyword: type → wait for suggestions → click best match
      3. Close the sub-panel with Escape
    """
    if not keywords:
        return

    # Open the tag sub-panel by clicking the BUTTON.tag__btn-tag
    opened = page.evaluate(
        '''() => {
            var btn = document.querySelector("button.tag__btn-tag");
            if (btn && btn.offsetParent !== null) { btn.click(); return true; }
            return false;
        }'''
    )

    if not opened:
        log.warning('Could not open tag panel (.tag__btn-tag not found)')
        return

    time.sleep(1.2)
    added = 0

    for kw in keywords[:max_tags]:
        # Find and focus the visible tag search input
        inp_found = page.evaluate(
            # placeholders: 标签 or 关键词
            '''() => {
                var inputs = Array.from(document.querySelectorAll("input"));
                var inp = null;
                for (var i = 0; i < inputs.length; i++) {
                    var el = inputs[i];
                    if (el.offsetParent !== null && el.placeholder &&
                        (el.placeholder.indexOf("标签") >= 0 ||
                         el.placeholder.indexOf("关键词") >= 0)) {
                        inp = el;
                        break;
                    }
                }
                if (inp) { inp.focus(); return true; }
                return false;
            }'''
        )

        if not inp_found:
            log.warning('Tag input not found — stopping at %d tags', added)
            break

        # Clear existing text and type the keyword
        page.keyboard.press('Control+a')
        page.keyboard.type(kw, delay=30)
        time.sleep(1.5)   # wait for tag suggestions to load

        # Click best matching suggestion.
        # Look inside .mark_selection_box (the tag panel container) to avoid
        # accidentally matching TOC items or other li elements on the page.
        result = page.evaluate('''(kw) => {
            var kwl = kw.toLowerCase();

            // Scope to the tag suggestion container
            var container = document.querySelector(".mark_selection_box")
                         || document.querySelector(".el-select-dropdown:not([style*='display: none'])")
                         || document;

            var lis = Array.from(container.querySelectorAll("li")).filter(function(li) {
                if (!li.offsetParent) return false;
                // Skip navigation rows (我的关注 / 我的采集 / 退出)
                if (li.closest(".user-option-box") || li.closest("[class*='user-option']"))
                    return false;
                var t = li.textContent.trim();
                return t.length > 0 && t.length < 60;
            });

            if (lis.length === 0) return null;

            // Prefer exact match, then prefix, then first result
            var exact = null, prefix = null;
            for (var i = 0; i < lis.length; i++) {
                var t = lis[i].textContent.trim().toLowerCase();
                if (t === kwl) { exact = lis[i]; break; }
                if (!prefix && t.indexOf(kwl) === 0) prefix = lis[i];
            }
            var chosen = exact || prefix || lis[0];
            if (chosen) {
                chosen.click();
                return chosen.textContent.trim();
            }
            return null;
        }''', kw)

        if result:
            log.debug('  Tag %r -> %r', kw, result)
            added += 1
        else:
            log.warning('  No tag suggestion found for %r', kw)

        time.sleep(0.5)

    # Close the tag sub-panel by clicking its "确认" button.
    # Do NOT use Escape — it closes the entire publish dialog.
    closed = page.evaluate('''() => {
        // 1. Look for a visible "确认" button scoped to the tag panel area
        var panel = document.querySelector(".mark_selection_box, .tag-select-panel, [class*='tag__panel']");
        if (panel) {
            var btn = Array.from(panel.querySelectorAll("button, span[class*='confirm'], div[class*='confirm']"))
                          .find(function(b) {
                              return b.offsetParent !== null && b.textContent.trim() === "确认";
                          });
            if (btn) { btn.click(); return "panel-confirm"; }
        }
        // 2. Fallback: any visible "确认" button in the dialog that is NOT the cover confirm
        var btns = Array.from(document.querySelectorAll("button"));
        var b = btns.find(function(b) {
            return b.offsetParent !== null && b.textContent.trim() === "确认" &&
                   !b.closest(".vicp-operate");
        });
        if (b) { b.click(); return "fallback-confirm"; }
        // 3. Last resort: click abstract textarea
        var ta = document.querySelector("textarea.el-textarea__inner");
        if (ta) { ta.click(); return "textarea"; }
        return null;
    }''')
    time.sleep(0.5)
    log.info('  Tags added: %d (panel closed: %s)', added, closed)


def set_cover_from_first_image(page: Page) -> None:
    """
    Select cover image from article content in the publish dialog.

    Flow:
      1. The .img-selection-list shows thumbnails of all article images.
         The first one is our cover.png (prepended as the very first content image).
      2. Click the first img.select-cover thumbnail.
      3. The vue-image-crop-upload editor appears.
      4. Click div.vicp-operate-btn ("确认上传") to confirm.
    """
    # Click the first content-image thumbnail in the cover selection grid
    clicked = page.evaluate('''() => {
        var item = document.querySelector(".img-selection-item img.select-cover");
        if (item && item.offsetParent !== null) {
            item.click();
            return item.src.substring(0, 60);
        }
        // Fallback: any clickable thumbnail in img-selection-box
        var any = document.querySelector(".img-selection-box img");
        if (any && any.offsetParent !== null) {
            any.click();
            return "fallback:" + any.src.substring(0, 60);
        }
        return null;
    }''')

    if not clicked:
        log.warning('Cover: no image thumbnail found in img-selection-list')
        return

    log.debug('Cover: clicked thumbnail %s', clicked)
    time.sleep(2.0)   # wait for vue-image-crop-upload to open

    # Click "确认上传" in the image editor
    confirmed = page.evaluate('''() => {
        var btn = document.querySelector(".vicp-operate-btn");
        if (btn && btn.offsetParent !== null) {
            btn.click();
            return btn.textContent.trim();
        }
        // Fallback: button containing 确认
        var btns = Array.from(document.querySelectorAll("button, div[class*=operate]"));
        var b = btns.find(function(b) {
            return b.offsetParent !== null && b.textContent.trim().includes("确认");
        });
        if (b) { b.click(); return b.textContent.trim(); }
        return null;
    }''')

    time.sleep(1.5)
    if confirmed:
        log.debug('Cover: confirmed — %s', confirmed)
    else:
        log.warning('Cover: could not find 确认上传 button')


def confirm_publish(page: Page, dry_run: bool = False, draft: bool = True) -> None:
    """
    Finalize the publish dialog.
    draft=True  → click "保存为草稿"  (default — safer for bulk runs)
    draft=False → click "发布文章"    (immediate publish)
    dry_run     → close dialog without clicking anything
    """
    if dry_run:
        log.info('  [dry-run] Skipping final click')
        page.keyboard.press('Escape')
        return

    # Safety check: if dialog was accidentally closed (e.g. by Escape), re-open it.
    dialog_open = page.evaluate('''() => {
        var m = document.querySelector(".modal__inner-2");
        return !!(m && m.offsetParent);
    }''')
    if not dialog_open:
        log.warning('Publish dialog was closed — re-opening...')
        page.locator('.btn-publish').click()
        time.sleep(2.5)

    # Step 1: click 保存为草稿
    try:
        draft_btn = page.locator('button.btn-b-normal.ml16').filter(has_text='保存为草稿')
        draft_btn.wait_for(state='visible', timeout=5000)
        draft_btn.click()
        log.info('  Clicked: 保存为草稿')
    except Exception as e:
        log.warning('  保存为草稿 click failed: %s', e)

    if draft:
        time.sleep(3)
        return

    # Step 2: click 取消 to close the dialog cleanly
    time.sleep(1)
    page.evaluate('''() => {
        var btns = Array.from(document.querySelectorAll("button"));
        var btn = btns.find(function(b) {
            return b.offsetParent !== null && b.textContent.trim() === "取消";
        });
        if (btn) btn.click();
    }''')
    log.info('  Clicked: 取消')
    time.sleep(1.5)

    # Step 3: re-open publish dialog via toolbar button
    page.evaluate('''() => {
        var btn = document.querySelector(".btn-publish");
        if (btn) btn.dispatchEvent(new MouseEvent("click", {bubbles: true, cancelable: true}));
    }''')
    log.info('  Re-opened publish dialog')
    time.sleep(2.5)

    # Step 4: click 发布文章 using dispatchEvent (Playwright locator doesn't trigger Vue handler)
    result = page.evaluate('''() => {
        var btns = Array.from(document.querySelectorAll("button"));
        var btn = btns.find(function(b) {
            return b.offsetParent !== null && b.textContent.trim() === "发布文章";
        });
        if (btn) {
            btn.dispatchEvent(new MouseEvent("click", {bubbles: true, cancelable: true, view: window}));
            return btn.textContent.trim();
        }
        return null;
    }''')
    if result:
        log.info('  Clicked: 发布文章')
        time.sleep(5)
    else:
        log.warning('  发布文章 button not found')


# ══════════════════════════════════════════════════════════════════════════════
# Per-post pipeline
# ══════════════════════════════════════════════════════════════════════════════

def publish_post(context, post_dir: Path,
                 dry_run: bool = False, draft: bool = True) -> bool:
    """
    Full publish pipeline for one post directory.
    Opens a new browser tab, processes the post, then closes the tab.

    draft=True  → save as 草稿 (default for batch runs)
    draft=False → publish immediately
    Returns True on success.
    """
    optimize_md = post_dir / 'index_optimize.md'
    title_md    = post_dir / 'title.md'
    abstract_md = post_dir / 'abstract.md'
    category_md = post_dir / 'category.md'
    cover_png   = post_dir / 'cover.png'
    keywords_md = post_dir / 'cover_keywords.md'

    for f in [optimize_md, title_md, abstract_md, category_md]:
        if not f.exists():
            log.error('  Missing required file: %s', f.name)
            return False

    title    = title_md.read_text(encoding='utf-8').strip()
    abstract = abstract_md.read_text(encoding='utf-8').strip()
    category = category_md.read_text(encoding='utf-8').strip()

    page = context.new_page()

    # Tags: cover_keywords.md — all lines are keywords (no title on line 1)
    keywords = []
    if keywords_md.exists():
        lines = keywords_md.read_text(encoding='utf-8').strip().splitlines()
        keywords = [l.strip() for l in lines if l.strip()]

    try:
        # ── Step 1: Navigate to the new-article editor ────────────────────────
        new_article(page)
        time.sleep(1.5)

        # ── Step 2: Set title ─────────────────────────────────────────────────
        set_title(page, title)
        time.sleep(1.0)

        # ── Step 3: Clear editor, then paste segments in order ────────────────
        segments = build_content_segments(post_dir)

        # Focus editor and clear any placeholder content
        try:
            page.evaluate('''() => {
                var ed = document.querySelector(".editor__inner");
                if (ed) { ed.focus(); }
            }''')
            time.sleep(0.5)
            page.keyboard.press('Control+A')
            time.sleep(0.3)
            page.keyboard.press('Delete')
            time.sleep(0.5)
        except Exception:
            pass

        img_total = sum(1 for t, _ in segments if t == 'image')
        img_ok    = 0
        has_cover = False

        for seg_type, seg_val in segments:
            if seg_type == 'image':
                is_cover = (seg_val.name == 'cover.png')
                ok = paste_image_to_editor(page, seg_val)
                if ok:
                    img_ok += 1
                    if is_cover:
                        has_cover = True
                else:
                    log.warning('  Image paste failed: %s', seg_val.name)
            else:
                paste_text_to_editor(page, seg_val)

            # After each segment: move cursor to absolute end so next paste
            # appends instead of replacing a selected image/text.
            time.sleep(0.5)
            try:
                page.keyboard.press('Escape')       # deselect any selected widget
                time.sleep(0.3)
                page.keyboard.press('Control+End')  # jump to end of document
                time.sleep(0.3)
                page.keyboard.press('Enter')        # blank line before next segment
            except Exception:
                pass
            time.sleep(1.0)   # human-like pause between segments

        log.info('  Segments: %d images pasted (%d/%d ok, cover=%s)',
                 img_total, img_ok, img_total, 'ok' if has_cover else 'FAIL')
        time.sleep(1.5)

        # ── Step 4: Open publish dialog ───────────────────────────────────────
        open_publish_dialog(page)
        time.sleep(2.0)

        # ── Step 5: Fill publish dialog fields ────────────────────────────────
        set_abstract(page, abstract)
        time.sleep(1.0)
        set_cover_from_first_image(page)
        time.sleep(1.5)
        try:
            set_category(page, category)
            time.sleep(1.0)
        except Exception as e:
            log.warning('  set_category failed (skipping): %s', e)
        set_article_type_original(page)
        time.sleep(1.0)
        set_creation_statement(page)
        time.sleep(1.0)
        try:
            add_tags(page, keywords)
            time.sleep(1.0)
        except Exception as e:
            log.warning('  add_tags failed (skipping): %s', e)

        # ── Step 6: Confirm publish / save draft ──────────────────────────────
        confirm_publish(page, dry_run=dry_run, draft=draft)
        time.sleep(3)   # wait for publish to complete before closing tab

        log.info('  Done: %s', title)
        return True

    finally:
        try:
            page.close()
            log.debug('  Tab closed')
        except Exception:
            pass


# ══════════════════════════════════════════════════════════════════════════════
# CLI
# ══════════════════════════════════════════════════════════════════════════════

# ── Delay helpers ─────────────────────────────────────────────────────────────

def _jitter(lo: float, hi: float) -> float:
    return random.uniform(lo, hi)


def _sleep_between_posts(n: int, break_every: int) -> None:
    """
    Randomised inter-post delay.
    Every break_every posts take a longer pause to reduce detection risk.
    """
    if n > 0 and n % 50 == 0:
        secs = _jitter(300, 480)   # 5-8 min every 50 posts
        log.info('  [rate-limit break] Sleeping %.0fs (50-post checkpoint)...', secs)
        time.sleep(secs)
    elif n > 0 and n % break_every == 0:
        secs = _jitter(90, 150)    # 1.5-2.5 min every break_every posts
        log.info('  [break] Sleeping %.0fs (%d-post checkpoint)...', secs, break_every)
        time.sleep(secs)
    else:
        secs = _jitter(18, 40)     # 18-40s between normal posts
        log.info('  Waiting %.0fs...', secs)
        time.sleep(secs)


# ── CLI ───────────────────────────────────────────────────────────────────────

def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog='csdn_publisher',
        description='Publish blog posts to CSDN via Playwright CDP automation.',
    )
    p.add_argument('posts_dir',
                   help='root of the YYYY/MM/slug post tree (e.g. d:\\wp_posts)')
    p.add_argument('--one', metavar='REL_PATH',
                   help='publish a single post (e.g. 2019/07/my-slug)')
    p.add_argument('--dry-run', action='store_true',
                   help='fill form but do NOT click the final button')
    p.add_argument('--publish', action='store_true',
                   help='publish immediately (default: save as draft 草稿)')
    p.add_argument('--limit', type=int, default=0, metavar='N',
                   help='stop after N posts (0 = no limit)')
    p.add_argument('--break-every', type=int, default=10, metavar='N',
                   help='take an extra break every N posts (default: 10)')
    p.add_argument('--cdp', default=CDP_URL,
                   help='Chrome DevTools Protocol URL (default: %(default)s)')
    p.add_argument('-v', '--verbose', action='store_true')
    return p


def main() -> None:
    args = _build_parser().parse_args()
    if args.verbose:
        logging.getLogger().setLevel(logging.DEBUG)

    posts_dir = Path(args.posts_dir)
    draft     = not args.publish        # default: save as draft

    with sync_playwright() as p:
        log.info('Connecting to Chrome at %s ...', args.cdp)
        browser = p.chromium.connect_over_cdp(args.cdp)
        context = browser.contexts[0]
        log.info('Connected. Pages open: %d', len(context.pages))
        log.info('Mode: %s', 'dry-run' if args.dry_run else ('draft 草稿' if draft else 'PUBLISH'))

        # ── Single post mode ──────────────────────────────────────────────────
        if args.one:
            post_dir = posts_dir / args.one
            if not post_dir.is_dir():
                log.error('Directory not found: %s', post_dir)
                sys.exit(1)
            ok = publish_post(context, post_dir, dry_run=args.dry_run, draft=draft)
            if ok and not args.dry_run:
                done = load_progress()
                done.add(args.one.replace('/', os.sep))
                save_progress(done)
            return

        # ── Batch mode ────────────────────────────────────────────────────────
        done = load_progress()

        # Collect pending posts; skip 2026 posts without a title
        post_dirs = []
        skipped_no_title = 0
        for root, dirs, files in os.walk(posts_dir):
            dirs.sort()
            if 'index_optimize.md' not in files:
                continue
            d = Path(root)
            rel = str(d.relative_to(posts_dir))
            # Skip 2026 posts that have no title (user instruction)
            if rel.startswith('2026') and 'title.md' not in files:
                skipped_no_title += 1
                log.debug('Skipping (no title, 2026): %s', rel)
                continue
            if 'title.md' not in files:
                log.debug('Skipping (no title.md): %s', rel)
                continue
            post_dirs.append(d)

        pending = [d for d in post_dirs
                   if str(d.relative_to(posts_dir)) not in done]

        if args.limit:
            pending = pending[:args.limit]

        log.info('Total found: %d  |  Done: %d  |  Skipped (no title): %d  |  Pending: %d',
                 len(post_dirs), len(done), skipped_no_title, len(pending))

        ok_count = err_count = consecutive_err = 0
        MAX_CONSECUTIVE = 3   # stop if this many posts fail in a row

        try:
            for i, post_dir in enumerate(pending, 1):
                rel = str(post_dir.relative_to(posts_dir))
                log.info('[%d/%d] %s', i, len(pending), rel)

                try:
                    ok = publish_post(context, post_dir,
                                      dry_run=args.dry_run, draft=draft)
                    if ok:
                        ok_count += 1
                        consecutive_err = 0
                        if not args.dry_run:
                            done.add(rel)
                            save_progress(done)
                    else:
                        err_count += 1
                        consecutive_err += 1
                        log.warning('  Post returned False — skipping')

                except KeyboardInterrupt:
                    raise   # let outer handler catch it

                except Exception as exc:
                    err_count += 1
                    consecutive_err += 1
                    log.error('  FAILED: %s', exc, exc_info=args.verbose)

                    # Longer cool-down after any error
                    extra = _jitter(30, 60)
                    log.info('  Error back-off: sleeping %.0fs...', extra)
                    time.sleep(extra)

                if consecutive_err >= MAX_CONSECUTIVE:
                    log.error('  %d consecutive failures — stopping to avoid '
                              'further errors. Resume with the same command.',
                              MAX_CONSECUTIVE)
                    break

                if i < len(pending):
                    _sleep_between_posts(i, args.break_every)

        except KeyboardInterrupt:
            log.info('Interrupted by user (Ctrl-C). Progress saved.')

        log.info('Session finished — %d saved/published, %d failed  '
                 '| total done: %d/%d',
                 ok_count, err_count, len(done), len(post_dirs))


if __name__ == '__main__':
    main()
