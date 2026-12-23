# -*- coding: utf-8 -*-
"""test_wizard_ui.py — 数据导入向导（4 步）Playwright 验收。

覆盖：
  a) 三种视口 × 四步：步骤条 / footer 按钮 / 右侧预览区都在视口内，
     按钮中心 elementFromPoint 命中自身；
  b) 真实拖放：把列标签拖到 y 槽位 → 映射改变、预览 SVG 改变；
  c) 「按推荐直接创建」一键建图；
  d) 同一文件二次导入 → 记忆提示「已沿用上次」+ 映射沿用；
  e) G02 键盘穿透：对话框打开时 Delete / Ctrl+Z 不作用到画布，
     关闭后 Ctrl+Z 撤销恢复；
  f) Excel（xlsx）导入：预览对话框 → 继续 → 新向导 → 创建成功。

需要 Python playwright + 可用浏览器；不可用时整体 skip。交互一律用
page.mouse / page.keyboard 真实输入，仅状态断言用只读 evaluate。
"""
import base64
from hashlib import sha256
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from test_modal_layout import (
    HAS_PLAYWRIGHT, SAMPLE_CSV, VIEWPORTS, _ViewerServer, _launch_chromium,
    _make_xlsx, _playwright_ready, DOC_STATS_JS, OVERLAY_COUNT_JS,
    TOP_OVERLAY_TEXT_JS,
)

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
INSTRUMENT_FIXTURES = HERE / "fixtures" / "instruments"

# 「没有弹出文件选择框」受限环境提示是否出现在 #toast-root 中
FILE_NOTICE_JS = (
    "[...document.querySelectorAll('#toast-root > *')]"
    ".some(n => (n.textContent || '').includes('没有弹出文件选择框'))")

WIZARD_GEOM_JS = r"""
() => {
  const dlg = document.querySelector('.dw-modal');
  const r = dlg ? dlg.getBoundingClientRect() : null;
  const steps = document.querySelector('.dw-steps');
  const sr = steps ? steps.getBoundingClientRect() : null;
  const side = document.querySelector('.dw-side');
  const pr = side ? side.getBoundingClientRect() : null;
  const cur = document.querySelector('.dw-stepbtn-on');
  const stepTxt = cur ? (cur.textContent || '').trim() : '';
  const btns = [...document.querySelectorAll('.ui-modal-footer button')]
    .filter(b => !b.hidden).map(b => {
      const br = b.getBoundingClientRect();
      const cx = br.left + br.width / 2, cy = br.top + br.height / 2;
      const hit = document.elementFromPoint(cx, cy);
      return {label: (b.textContent || '').trim(),
              inView: cx >= 0 && cx <= innerWidth && cy >= 0 && cy <= innerHeight,
              hitSelf: !!(hit && (hit === b || b.contains(hit))),
              disabled: !!b.disabled};
    });
  return {dialog: r ? {top: r.top, bottom: r.bottom, left: r.left, right: r.right} : null,
          steps: sr ? {top: sr.top, bottom: sr.bottom} : null,
          side: pr ? {top: pr.top, bottom: pr.bottom, left: pr.left, right: pr.right} : null,
          stepTxt: stepTxt, vw: innerWidth, vh: innerHeight, buttons: btns};
}
"""


def _rect_in_view(rect, vw, vh, label, test):
    test.assertIsNotNone(rect, label + "：缺少元素")
    test.assertGreaterEqual(rect["top"], -0.5, "%s：顶部超出视口 %s" % (label, rect))
    test.assertLessEqual(rect["bottom"], vh + 0.5, "%s：底部超出视口 %s" % (label, rect))
    if "left" in rect:
        test.assertGreaterEqual(rect["left"], -0.5, "%s：左侧超出 %s" % (label, rect))
        test.assertLessEqual(rect["right"], vw + 0.5, "%s：右侧超出 %s" % (label, rect))


@unittest.skipUnless(HAS_PLAYWRIGHT,
                     "Python playwright + chromium/Chrome 不可用，跳过")
class WizardUITest(unittest.TestCase):
    def test_gcms_picker_single_run_and_structural_blanks(self):
        from test_ms_workbench_ui import make_cdf
        path = Path(self.fixtures) / 'single-gcms.cdf'
        make_cdf(path)
        page = self.open_page(1366, 768)
        with page.expect_file_chooser() as fc:
            self.import_button(page, '导入数据').click()
        # Registry detection also supports numbered/extensionless files; no
        # browser extension filter may hide any registered format, including QGD.
        self.assertEqual(fc.value.element.get_attribute('accept'), '')
        fc.value.set_files(str(path))
        page.wait_for_selector('.dw-step[data-step="instrument"]:not([hidden])')
        self.assertEqual(page.locator('input[name="instrument-layout"]:checked').input_value(), 'each')
        self.assertEqual(page.locator('[data-instrument-block]:checked').count(), 1)
        page.locator('[data-wizard-action="next"]').click()
        card = page.locator('[data-wizard-quickcard]').inner_text()
        self.assertIn('GC-MS TIC / BPC 色谱（单运行）', card)
        self.assertNotIn('多温度', card)
        self.assertNotIn('结构性空值', page.locator('[data-wizard-data] thead').inner_text())
        page.locator('.dw-steps [data-step-btn="1"]').click()
        page.locator('[data-instrument-block="bpc"]').check()
        page.locator('input[name="instrument-layout"][value="overlay"]').check()
        page.locator('[data-wizard-action="next"]').click()
        header = page.locator('[data-wizard-data] thead').inner_text()
        self.assertEqual(header.count('结构性空值（不同数据块）1001'), 2)
        self.assertNotIn('缺 1001', header)
        # Build both single-run curves with complete data, rather than treating
        # TIC/BPC as two runs of a multi-temperature overlay.
        page.locator('.dw-steps [data-step-btn="1"]').click()
        page.locator('input[name="instrument-layout"][value="each"]').check()
        page.locator('[data-wizard-action="next"]').click()
        page.locator('[data-wizard-quick]').click()
        page.wait_for_function("() => !document.querySelector('.dw-modal')")
        charts = page.evaluate('App.doc.elements.filter(e=>e.type==="chart").map(e=>e.chart)')
        self.assertEqual(len(charts), 2)
        for chart in charts:
            self.assertEqual(chart['chartType'], 'line')
            self.assertEqual(len(chart['data']['inline']['rows']), 1001)
            self.assertEqual(chart['characterization']['technique'], 'GC-MS')
        while page.locator('#modal-root > .ui-modal-overlay').count():
            page.locator('#modal-root > .ui-modal-overlay').last.locator('.ui-modal-close').click()
        page.locator('#tab-store').click()
        page.locator('#panel-store').get_by_role('button', name='保存', exact=True).click()
        page.wait_for_function("() => document.querySelector('#toast-root').textContent.includes('已保存到本机工程库')")
        feedback = page.locator('#toast-root').inner_text()
        for phrase in ['本浏览器', '逐峰复核', '原始数据文件未嵌入', '峰表', '导出工程文件']:
            self.assertIn(phrase, feedback)

    @classmethod
    def setUpClass(cls):
        if not SAMPLE_CSV.exists():
            raise unittest.SkipTest("缺少 examples/sample.csv")
        cls.datadir = tempfile.mkdtemp(prefix="fig-wizui-data-")
        cls.fixtures = tempfile.mkdtemp(prefix="fig-wizui-fix-")
        venv_python = ROOT / ".venv" / "Scripts" / "python.exe"
        cls.server = _ViewerServer(
            cls.datadir,
            python_exe=os.environ.get('FIGURE_TEST_PYTHON',
                str(venv_python) if venv_python.is_file() else None))
        try:
            cls.server.wait_ready()
        except Exception:
            cls.server.stop()
            shutil.rmtree(cls.datadir, ignore_errors=True)
            shutil.rmtree(cls.fixtures, ignore_errors=True)
            raise
        cls.csv_path = str(SAMPLE_CSV)
        cls.xlsx_path = str(Path(cls.fixtures) / "wizui-fixture.xlsx")
        try:
            _make_xlsx(cls.xlsx_path)
        except Exception as exc:
            cls.xlsx_path = None
            cls._xlsx_error = exc

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()
        shutil.rmtree(cls.datadir, ignore_errors=True)
        shutil.rmtree(cls.fixtures, ignore_errors=True)

    def setUp(self):
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        self.browser = _launch_chromium(self._pw)

    def tearDown(self):
        try:
            self.browser.close()
        finally:
            self._pw.stop()

    # ---------------------------------------------------------- helpers

    def open_page(self, vw, vh):
        ctx = self.browser.new_context(viewport={"width": vw, "height": vh})
        page = ctx.new_page()
        page.goto(self.server.base + "/", wait_until="domcontentloaded")
        page.wait_for_selector("#panel-import button", timeout=20000)
        page.wait_for_timeout(1200)
        return page

    def import_button(self, page, name):
        return page.locator("#panel-import").get_by_role(
            "button", name=name, exact=True)

    def wait_overlays(self, page, count, timeout=15000):
        page.wait_for_function(
            "document.querySelectorAll('#modal-root > .ui-modal-overlay')"
            ".length === %d" % count, timeout=timeout)

    def open_wizard(self, page, path=None):
        path = path or self.csv_path
        with page.expect_file_chooser() as fc_info:
            self.import_button(page, "导入数据").click()
        fc_info.value.set_files(path)
        page.wait_for_selector(".dw-modal", timeout=20000)
        self.wait_overlays(page, 1)

    def goto_step(self, page, n):
        page.locator('.dw-steps [data-step-btn="%d"]' % n).click()
        page.wait_for_timeout(250)

    def stats(self, page):
        return page.evaluate(DOC_STATS_JS)

    def create_via_footer(self, page):
        btn = page.locator(".ui-modal-footer button").filter(
            has_text="创建图表")
        box = btn.bounding_box()
        self.assertIsNotNone(box, "footer 缺少「创建图表」")
        page.mouse.click(box["x"] + box["width"] / 2,
                         box["y"] + box["height"] / 2)

    # ------------------------------------------------------------ tests

    STEPBTN_MEASURE_JS = r"""
(sel) => {
  const b = document.querySelector(sel);
  if (!b) return null;
  const cs = getComputedStyle(b);
  const parse = s => {
    const m = String(s).match(/[\d.]+/g);
    return m && m.length >= 3 ? m.slice(0, 3).map(Number) : null;
  };
  const lum = rgb => rgb
    ? (0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]) / 255 : null;
  const c = parse(cs.color), bg = parse(cs.backgroundColor);
  const lc = lum(c), lb = lum(bg);
  return {text: (b.textContent || '').trim(),
          cls: b.className,
          color: cs.color, bg: cs.backgroundColor,
          lumDiff: (lc != null && lb != null) ? Math.abs(lc - lb) : null,
          hovered: b.matches(':hover')};
}
"""

    def assert_stepbtn_visible(self, page, label):
        """当前步按钮：文字非空、color≠bg、亮度差≥0.4（悬停/不悬停都查）。"""
        m = page.evaluate(self.STEPBTN_MEASURE_JS, ".dw-stepbtn-on")
        self.assertIsNotNone(m, label + "：缺少 .dw-stepbtn-on")
        self.assertTrue(m["text"], "%s：当前步按钮文字为空 %r" % (label, m))
        self.assertNotEqual(m["color"], m["bg"],
                            "%s：文字色与背景色相同 %s" % (label, m))
        self.assertIsNotNone(m["lumDiff"], label + "：无法解析颜色")
        self.assertGreaterEqual(m["lumDiff"], 0.4,
                                "%s：亮度差不足 0.4（%s）" % (label, m))

    def hover_stepbtn(self, page, on=True):
        if on:
            box = page.locator(".dw-stepbtn-on").bounding_box()
            self.assertIsNotNone(box, "当前步按钮无 bounding box")
            page.mouse.move(box["x"] + box["width"] / 2,
                            box["y"] + box["height"] / 2)
            # 等 :hover 真实生效（固定 sleep 在重排/动画下不可靠）
            try:
                page.wait_for_function(
                    "document.querySelector('.dw-stepbtn-on') && "
                    "document.querySelector('.dw-stepbtn-on')"
                    ".matches(':hover')", timeout=3000)
            except Exception:
                pass  # 由下方 hovered 断言给出可读失败
        else:
            page.mouse.move(4, 4)
            try:
                page.wait_for_function(
                    "!(document.querySelector('.dw-stepbtn-on') && "
                    "document.querySelector('.dw-stepbtn-on')"
                    ".matches(':hover'))", timeout=3000)
            except Exception:
                pass
            page.wait_for_timeout(150)

    def clear_toasts(self, page):
        """移除瞬时 toast：openData 的 6s 延迟提示（ms:9000）会盖住
        步骤条右侧按钮，与本用例断言的样式无关，先清掉再测 :hover。"""
        page.evaluate(
            "document.querySelectorAll('#toast-root > *')"
            ".forEach(n => n.remove())")

    def check_step_arrival(self, page, step, label):
        """到达 step 后：不悬停与悬停两种状态都验证当前步可读性。"""
        self.clear_toasts(page)
        cur = ".dw-stepbtn-on"
        on_step = page.evaluate(
            "document.querySelector('%s') && "
            "document.querySelector('%s').getAttribute('data-step-btn')"
            % (cur, cur))
        self.assertEqual(on_step, str(step),
                         "%s：当前步应为 %d，实际 %r" % (label, step, on_step))
        self.hover_stepbtn(page, on=False)
        self.assert_stepbtn_visible(page, label + " 不悬停")
        self.hover_stepbtn(page, on=True)
        m = page.evaluate(self.STEPBTN_MEASURE_JS, ".dw-stepbtn-on")
        self.assertTrue(m and m["hovered"],
                        label + "：鼠标未悬停在当前步按钮上")
        self.assert_stepbtn_visible(page, label + " 悬停")
        self.hover_stepbtn(page, on=False)

    def test_stepbtn_current_step_visible(self):
        """当前步按钮文字在悬停/不悬停下都可读（三种到达方式 × 三视口）。"""
        for vw, vh in VIEWPORTS:
            with self.subTest(viewport="%dx%d" % (vw, vh)):
                page = self.open_page(vw, vh)
                self.open_wizard(page)

                def reset_to_step1():
                    page.locator('.dw-steps [data-step-btn="1"]').click()
                    page.wait_for_timeout(250)

                # 方式 1：点击步骤条按钮
                for step in (2, 3, 4):
                    page.locator(
                        '.dw-steps [data-step-btn="%d"]' % step).click()
                    page.wait_for_timeout(250)
                    self.check_step_arrival(
                        page, step, "视口%s 步骤条→%d步" % ((vw, vh), step))

                # 方式 2：点击 footer「下一步」
                reset_to_step1()
                for step in (2, 3, 4):
                    btn = page.locator(".ui-modal-footer button").filter(
                        has_text="下一步")
                    box = btn.bounding_box()
                    self.assertIsNotNone(box, "缺少「下一步」")
                    page.mouse.click(box["x"] + box["width"] / 2,
                                     box["y"] + box["height"] / 2)
                    page.wait_for_timeout(250)
                    self.check_step_arrival(
                        page, step, "视口%s 下一步→%d步" % ((vw, vh), step))

                # 方式 3：键盘 Enter（每次到达新步骤后焦点在该步首个控件，
                # 再按 Enter 触发 footer 主按钮=下一步；第 4 步不再按，
                # 避免触发创建）
                reset_to_step1()
                page.wait_for_timeout(200)
                for step in (2, 3, 4):
                    page.keyboard.press("Enter")
                    page.wait_for_timeout(300)
                    self.check_step_arrival(
                        page, step, "视口%s Enter→%d步" % ((vw, vh), step))
                page.context.close()

    def test_step_layout_all_viewports(self):
        """a) 3 视口 × 4 步：步骤条/按钮/预览区在视口内且命中自身。"""
        for vw, vh in VIEWPORTS:
            with self.subTest(viewport="%dx%d" % (vw, vh)):
                page = self.open_page(vw, vh)
                self.open_wizard(page)
                for step in (1, 2, 3, 4):
                    if step > 1:
                        self.goto_step(page, step)
                    geom = page.evaluate(WIZARD_GEOM_JS)
                    label = "视口 %dx%d 第%d步" % (vw, vh, step)
                    _rect_in_view(geom["dialog"], vw, vh, label + " 对话框", self)
                    _rect_in_view(geom["steps"], vw, vh, label + " 步骤条", self)
                    _rect_in_view(geom["side"], vw, vh, label + " 预览区", self)
                    self.assertTrue(geom["buttons"], label + "：footer 无按钮")
                    for btn in geom["buttons"]:
                        self.assertTrue(btn["inView"],
                                        "%s：按钮「%s」中心在视口外" % (label, btn["label"]))
                        self.assertTrue(btn["hitSelf"],
                                        "%s：elementFromPoint 未命中「%s」" % (label, btn["label"]))
                page.context.close()

    def test_drag_column_chip_to_slot(self):
        """b) 真实拖放列标签到 y 槽：映射改变且预览 SVG 改变。"""
        page = self.open_page(1024, 689)
        self.open_wizard(page)
        self.goto_step(page, 2)

        before_svg = page.evaluate(
            "document.querySelector('.dw-preview') ? "
            "document.querySelector('.dw-preview').innerHTML.length : -1")
        # R4-HB：line_multi/scatter 的 y 槽为多列控件（chip），其他模板仍是单选
        wide_y = page.locator(".dw-ycol-wrap").count() >= 1
        if wide_y:
            before_val = page.evaluate(
                "() => [...document.querySelectorAll('.dw-ycol-chip')]"
                ".map(c => c.getAttribute('data-col'))")
        else:
            before_val = page.locator(
                '.dw-slot[data-slot="y"] select[data-wizard-slot]'
            ).input_value()

        chip = page.locator('.dw-chip[data-col="value2"]')
        slot = page.locator('.dw-slot[data-slot="y"]')
        self.assertTrue(chip.count() >= 1, "缺少列标签 value2")
        # HTML5 拖放需要真实鼠标轨迹：按下 → 分段移动 → 松开
        cb = chip.bounding_box()
        sb = slot.bounding_box()
        self.assertIsNotNone(cb and sb)
        sx, sy = cb["x"] + cb["width"] / 2, cb["y"] + cb["height"] / 2
        # R4-HB：y 槽变高后中心贴近视口底部，拖动中易触发自动滚动导致
        # drop 落空；改落在槽位上部（标签行，仍在 box 内）。
        tx, ty = sb["x"] + sb["width"] / 2, sb["y"] + min(28, sb["height"] * 0.3)
        page.mouse.move(sx, sy)
        page.mouse.down()
        for i in range(1, 13):
            page.mouse.move(sx + (tx - sx) * i / 12,
                            sy + (ty - sy) * i / 12)
            page.wait_for_timeout(30)
        page.mouse.up()
        page.wait_for_timeout(600)

        if wide_y:
            after_val = page.evaluate(
                "() => [...document.querySelectorAll('.dw-ycol-chip')]"
                ".map(c => c.getAttribute('data-col'))")
            self.assertIn("value2", after_val,
                          "拖放未把 value2 加入纵轴列（%r）" % (after_val,))
        else:
            after_val = page.locator(
                '.dw-slot[data-slot="y"] select[data-wizard-slot]'
            ).input_value()
            self.assertNotEqual(after_val, before_val,
                                "拖放未改变 y 槽映射（%r → %r）" % (before_val, after_val))
            self.assertEqual(after_val, "value2")
        after_svg = page.evaluate(
            "document.querySelector('.dw-preview').innerHTML.length")
        self.assertNotEqual(after_svg, before_svg,
                            "映射改变后预览 SVG 未变化")
        page.context.close()

    def test_txt_headerless_comments_and_table_reparse(self):
        """Real file picker, preview and commit. Include malformed rows and a table."""
        sandbox = tempfile.TemporaryDirectory(prefix="figure-txt-")
        self.addCleanup(sandbox.cleanup)
        self.server = _ViewerServer(sandbox.name, python_exe=os.environ.get("FIGURE_TEST_PYTHON"))
        self.addCleanup(self.server.stop)
        self.server.wait_ready()
        page = self.open_page(1024, 689)
        page.set_default_timeout(6000)
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        raw = b"1000\t120\n1001\t125\n1002\t129\n1003\t100\n"
        for broken in (b"1000,Intensity\n" + raw, b"\t" + raw):
            with page.expect_file_chooser() as choose:
                self.import_button(page, "导入数据").click()
            with page.expect_response("**/api/import-txt") as response:
                choose.value.set_files(dict(name="bad.txt", mimeType="text/plain", buffer=broken))
            self.assertEqual(response.value.status, 400)
            self.assertIn("第 1 行", response.value.json()["error"])
            self.assertFalse(page.locator(".dw-modal").count())
            self.assertEqual(self.stats(page)["elements"], 0)

        def create(name, contents, *, table=False):
            self.open_wizard(page, dict(name=name, mimeType="text/plain", buffer=contents))
            if table:
                page.select_option("[data-parse-delimiter]", ";")
            else:
                self.assertEqual(page.locator("[data-parse-delimiter]").count(), 0)
            page.click("[data-wizard-quick]")
            self.wait_overlays(page, 0)
            chart = page.evaluate("App.doc.elements.find(e=>e.type==='chart').chart")
            source = chart["data"]["source_info"]
            self.assertEqual(source["sha256"], sha256(contents).hexdigest())
            if not table:
                self.assertEqual(chart["chartType"], "line")
                self.assertEqual(chart["presentation"]["plot"]["lineOrder"], "input")
            return chart["data"]["inline"]["rows"], source

        rows, _ = create("raw.txt", raw)
        self.assertEqual(rows, [[1000, 120], [1001, 125], [1002, 129], [1003, 100]])
        headers = ["# Synthetic", "# Laser: 633 nm", "# Exposure: 8 s", "# Accumulations: 4"]
        points = [[1000 + 2 * i, 160 + i] for i in range(451)]
        contents = "\r\n".join(headers + [f"{x}  {y}" for x, y in points]).encode("utf-8-sig")
        rows, source = create("spectrum.TXT", contents)
        self.assertEqual(source["headers"], headers)
        self.assertEqual(rows, points)
        rows, source = create("table.txt", b"1;2;3\n4;5;6\n7;8;9\n", table=True)
        self.assertFalse(source["has_header"])
        self.assertEqual(rows, [[1, 2, 3], [4, 5, 6], [7, 8, 9]])
        self.assertFalse(errors)

    def test_quick_create_button(self):
        """c) 「按推荐直接创建」一键建图成功。"""
        # This checks growth on one canvas. With an existing document, import
        # deliberately opens a second tab, so counts would compare two files.
        sandbox = tempfile.TemporaryDirectory(prefix="figure-quick-create-")
        self.addCleanup(sandbox.cleanup)
        self.server = _ViewerServer(sandbox.name, python_exe=os.environ.get("FIGURE_TEST_PYTHON"))
        self.addCleanup(self.server.stop)
        self.server.wait_ready()
        page = self.open_page(1024, 689)
        self.open_wizard(page)
        before = self.stats(page)
        page.locator("[data-wizard-quick]").click()
        self.wait_overlays(page, 0, timeout=20000)
        after = self.stats(page)
        self.assertIsNotNone(after and after["elements"])
        self.assertGreater(after["elements"], before["elements"],
                           "按推荐直接创建后元素数未增加")
        self.assertEqual(after["history"], before["history"] + 1)
        page.context.close()

    def test_memory_second_import(self):
        """d) 同一文件第二次导入：沿用上次映射并显示记忆提示。"""
        page = self.open_page(1024, 689)
        # 第一次：改 y → value2 后创建
        self.open_wizard(page)
        self.goto_step(page, 2)
        # R4-HB：line_multi/scatter 的 y 槽为多列控件——清空 chip 后经
        # 「添加列」选 value2（等价于原单选改映射，group 保留）
        wide_y = page.locator(".dw-ycol-wrap").count() >= 1
        if wide_y:
            for _ in range(6):
                rm = page.locator(".dw-ycol-rm").first
                if not rm.count():
                    break
                rm.click()
                page.wait_for_timeout(250)
            page.locator(".dw-ycol-addsel").select_option("value2")
            page.wait_for_timeout(300)
        else:
            page.locator('.dw-slot[data-slot="y"] select[data-wizard-slot]'
                         ).select_option("value2")
            page.wait_for_timeout(300)
        self.create_via_footer(page)
        self.wait_overlays(page, 0, timeout=20000)

        # 第二次：同一文件 → 记忆提示 + 映射沿用
        self.open_wizard(page)
        mem = page.locator(".dw-mem")
        self.assertTrue(mem.count() >= 1, "第二次导入应显示「已沿用上次」提示")
        self.assertIn("已沿用上次", mem.first.text_content())
        self.goto_step(page, 2)
        if wide_y:
            cols = page.evaluate(
                "() => [...document.querySelectorAll('.dw-ycol-chip')]"
                ".map(c => c.getAttribute('data-col'))")
            self.assertIn("value2", cols, "第二次导入应沿用上次 y 映射：%r" % cols)
        else:
            val = page.locator(
                '.dw-slot[data-slot="y"] select[data-wizard-slot]'
            ).input_value()
            self.assertEqual(val, "value2", "第二次导入应沿用上次 y 映射")
        page.context.close()

    def test_keyboard_shortcut_blocked_while_modal(self):
        """e) G02：对话框打开时 Delete/Ctrl+Z 不穿透到画布。"""
        page = self.open_page(1024, 689)
        # 先建一个图（quickCreate），元素会被选中
        self.open_wizard(page)
        page.locator("[data-wizard-quick]").click()
        self.wait_overlays(page, 0, timeout=20000)
        before = self.stats(page)
        self.assertGreater(before["elements"], 0, "前置建图失败")

        # 打开粘贴对话框（空 → 不脏），焦点放到「取消」按钮上
        self.import_button(page, "粘贴数据").click()
        page.wait_for_selector(".ui-modal", timeout=10000)
        self.wait_overlays(page, 1)
        cancel = page.locator(".ui-modal-footer button").filter(
            has_text="取消")
        if cancel.count() == 0:
            cancel = page.locator(".ui-modal-footer button").first
        cancel.focus()
        page.wait_for_timeout(150)

        stats0 = self.stats(page)
        page.keyboard.press("Delete")
        page.wait_for_timeout(200)
        self.assertEqual(self.stats(page), stats0,
                         "对话框打开时 Delete 穿透到了画布")
        page.keyboard.press("Control+z")
        page.wait_for_timeout(200)
        self.assertEqual(self.stats(page), stats0,
                         "对话框打开时 Ctrl+Z 穿透到了画布")

        # 关闭对话框（空粘贴框 Esc 直接关）→ Ctrl+Z 撤销恢复
        # （undo 以逆操作提交，history 长度 +1 而非 -1，故断元素数减少）
        page.keyboard.press("Escape")
        self.wait_overlays(page, 0, timeout=10000)
        page.keyboard.press("Control+z")
        page.wait_for_timeout(600)
        after = self.stats(page)
        self.assertIsNotNone(after)
        self.assertLess(after["elements"], stats0["elements"],
                        "关闭对话框后 Ctrl+Z 应撤销建图（元素数应减少）")
        page.context.close()

    def test_file_import_no_false_filechooser_toast(self):
        """文件导入成功后，不再误报「没有弹出文件选择框」（6s 定时器）。"""
        page = self.open_page(1024, 689)
        with page.expect_file_chooser() as fc_info:
            self.import_button(page, "导入数据").click()
        fc_info.value.set_files(self.csv_path)
        page.wait_for_selector(".dw-modal", timeout=20000)
        # 6s 定时器从 click 起算；向导打开 + 再等 7s 必然越过提示窗口
        # （提示 ms:9000，若误报则在 6–15s 内可见）。
        page.wait_for_timeout(7000)
        has_notice = page.evaluate(FILE_NOTICE_JS)
        self.assertFalse(has_notice,
                         "成功导入文件后不应出现「没有弹出文件选择框」提示")
        page.context.close()

    def test_filechooser_notice_fires_without_pick(self):
        """对照：点「导入数据」后不选文件，受限环境提示路径仍有效。"""
        page = self.open_page(1024, 689)
        with page.expect_file_chooser() as fc_info:
            self.import_button(page, "导入数据").click()
        # 不调用 set_files：模拟受限环境下文件选择框未产生选择
        page.wait_for_timeout(7000)
        has_notice = page.evaluate(FILE_NOTICE_JS)
        self.assertTrue(has_notice,
                        "未选择文件时应出现「没有弹出文件选择框」提示")
        page.context.close()

    def test_excel_import_creates_chart(self):
        """f) Excel（xlsx）导入：预览 → 继续 → 新向导 → 创建成功。"""
        if not self.xlsx_path:
            self.skipTest("openpyxl 不可用：%r" % getattr(self, "_xlsx_error", None))
        page = self.open_page(1024, 689)
        with page.expect_file_chooser() as fc_info:
            self.import_button(page, "导入数据").click()
        fc_info.value.set_files(self.xlsx_path)
        # 第 1 步：Excel 导入预览（工作表/表头）→ 「继续：选择模板」
        page.wait_for_selector(".ui-modal", timeout=30000)
        self.wait_overlays(page, 1)
        cont = page.locator(".ui-modal-footer button").filter(
            has_text="继续")
        box = cont.bounding_box()
        self.assertIsNotNone(box, "Excel 预览缺少「继续：选择模板」")
        page.mouse.click(box["x"] + box["width"] / 2,
                         box["y"] + box["height"] / 2)
        # 第 2 步：进入新数据向导 → 按推荐直接创建
        page.wait_for_selector(".dw-modal", timeout=20000)
        self.wait_overlays(page, 1)
        page.locator("[data-wizard-quick]").click()
        self.wait_overlays(page, 0, timeout=20000)
        created = page.evaluate("""file => App.doc.elements.some(el => {
          const info = el && el.type === 'chart' && el.chart.data.source_info;
          return info && (info.file_name === file || info.locator === file);
        })""", Path(self.xlsx_path).name)
        self.assertTrue(created, "Excel 导入应在当前标签页创建带该来源标识的图表")
        page.context.close()

    def test_duplicate_x_warning(self):
        """G22：sample.csv 折线折返警示（第1步推荐卡 + 第2步统计区）；
        无重复数据时不显示。"""
        page = self.open_page(1024, 689)
        self.open_wizard(page)  # examples/sample.csv
        # 第 1 步：推荐卡片旁警示含 "20" 与「折返」
        w1 = page.locator('.dw-step[data-step="1"] [data-wizard-dupwarn]')
        page.wait_for_selector(
            '.dw-step[data-step="1"] [data-wizard-dupwarn]', timeout=10000)
        self.assertGreaterEqual(w1.count(), 1, "第1步缺少折返警示")
        t1 = w1.first.inner_text()
        self.assertIn("20", t1, "第1步警示应含 dupX=20：%r" % t1)
        self.assertIn("折返", t1)
        # 第 2 步：统计区警示含 "20" 与 "40"
        self.goto_step(page, 2)
        page.wait_for_selector(
            '.dw-step[data-step="2"] [data-wizard-dupwarn]', timeout=10000)
        t2 = " ".join(page.locator(
            '.dw-step[data-step="2"] [data-wizard-dupwarn]'
        ).all_inner_texts())
        self.assertIn("20", t2, "第2步警示应含 dupX=20：%r" % t2)
        self.assertIn("40", t2, "第2步警示应含 dupPoints=40：%r" % t2)
        page.context.close()

        # 无重复数据（每条线每个 x 一个点）→ 不显示警示
        nodup = tempfile.NamedTemporaryFile(
            "w", suffix=".csv", delete=False, encoding="utf-8")
        try:
            nodup.write("time,value,category\n"
                        "2024-01-01,1,A\n2024-01-02,2,A\n"
                        "2024-01-01,3,B\n2024-01-02,4,B\n")
            nodup.close()
            page2 = self.open_page(1024, 689)
            self.open_wizard(page2, nodup.name)
            page2.wait_for_timeout(600)
            self.assertEqual(
                page2.locator("[data-wizard-dupwarn]").count(), 0,
                "无重复数据不应有折返警示")
            self.goto_step(page2, 2)
            page2.wait_for_timeout(400)
            self.assertEqual(
                page2.locator(
                    '.dw-step[data-step="2"] [data-wizard-dupwarn]').count(), 0,
                "第2步不应有折返警示")
            page2.context.close()
        finally:
            Path(nodup.name).unlink(missing_ok=True)

    # ------------------------------------------------ G19/G20 用例 ----

    CHARTS_JS = r"""
() => {
  const d = window.App && window.App.doc;
  const charts = ((d && d.elements) || []).filter(e => e && e.type === 'chart');
  return charts.map(c => ({
    id: c.id, name: c.name || null,
    inline: (c.chart && c.chart.data && c.chart.data.inline) ? {
      columns: c.chart.data.inline.columns.slice(),
      rows: c.chart.data.inline.rows
    } : null,
    source_info: (c.chart && c.chart.data) ? (c.chart.data.source_info || null) : null,
    bbox: {x: c.x_mm, y: c.y_mm, w: c.width_mm, h: c.height_mm}
  }));
}
"""
    HISTORY_JS = ("() => (((window.App && window.App.doc && "
                  "window.App.doc.history) || []).map(h => h.label || ''))")
    WIZ_JS = ("() => { const w = window.__lastDataWizard; return w ? {"
              "data: w.data(), edits: w.edits(), "
              "parse: w.parseState ? w.parseState() : null} : null; }")

    def _write_csv(self, name, text):
        p = Path(self.fixtures) / name
        p.write_text(text, encoding="utf-8")
        return str(p)

    def _cell(self, page, row, col):
        return page.locator(
            'td[data-cell-row="%d"][data-cell-col="%s"]' % (row, col))

    def _edit_cell(self, page, row, col, text, commit="enter"):
        cell = self._cell(page, row, col)
        cell.dblclick()
        page.wait_for_selector(".dw-cell-input", timeout=5000)
        if text is not None:
            page.keyboard.type(text)
        if commit == "enter":
            page.keyboard.press("Enter")
        else:
            page.keyboard.press("Escape")
        page.wait_for_timeout(400)

    def test_11_cell_edit_marks(self):
        """11：双击数值格改值 → Enter：新值显示、dw-cell-edited、title 含原值、
        「已修改 1 个单元格」、仍在第 1 步、对话框未关；另一格 Esc 取消。"""
        csv = self._write_csv("edit1.csv", "grp,val\nA,1.5\nB,2.5\nC,3.5\n")
        page = self.open_page(1024, 689)
        self.open_wizard(page, csv)
        page.wait_for_selector('td[data-cell-row="0"]', timeout=10000)
        # 原值 1.5
        self.assertEqual(self._cell(page, 0, "val").inner_text().strip(), "1.5")
        self._edit_cell(page, 0, "val", "9.5", "enter")
        cell = self._cell(page, 0, "val")
        self.assertIn("9.5", cell.inner_text())
        self.assertIn("dw-cell-edited", cell.get_attribute("class") or "")
        self.assertIn("1.5", cell.get_attribute("title") or "")
        page.wait_for_selector("[data-wizard-edits-count]", timeout=5000)
        self.assertIn("已修改 1 个单元格",
                      page.locator("[data-wizard-edits-count]").inner_text())
        # 仍在第 1 步、对话框未关
        self.assertEqual(page.locator(".dw-stepbtn-on").get_attribute("data-step-btn"), "1")
        self.assertTrue(page.locator(".dw-modal").count() >= 1)
        # handle.edits() 一致
        wiz = page.evaluate(self.WIZ_JS)
        self.assertEqual(len(wiz["edits"]), 1)
        self.assertEqual(wiz["edits"][0]["to"], 9.5)
        # 另一格进入编辑后 Esc：值不变、对话框仍在
        self._edit_cell(page, 1, "val", "8.8", "escape")
        self.assertEqual(self._cell(page, 1, "val").inner_text().strip(), "2.5")
        self.assertTrue(page.locator(".dw-modal").count() >= 1)
        self.assertEqual(len(page.evaluate(self.WIZ_JS)["edits"]), 1)
        page.context.close()

    def test_11b_edit_updates_preview_and_stats(self):
        """11b：改一格后预览 SVG 变化，且第 4 步行统计基于新数据。"""
        csv = self._write_csv("editb.csv", "grp,val\nA,1.5\nB,2.5\nC,3.5\n")
        page = self.open_page(1024, 689)
        self.open_wizard(page, csv)
        page.wait_for_selector('td[data-cell-row="0"]', timeout=10000)
        before_svg = page.evaluate(
            "document.querySelector('[data-wizard-preview]') ? "
            "document.querySelector('[data-wizard-preview]').innerHTML : ''")
        # 把 val 列一个数值改成缺失（NA）→ 该行应被排除，统计变化
        self._edit_cell(page, 0, "val", "NA", "enter")
        page.wait_for_timeout(500)
        after_svg = page.evaluate(
            "document.querySelector('[data-wizard-preview]') ? "
            "document.querySelector('[data-wizard-preview]').innerHTML : ''")
        self.assertNotEqual(before_svg, after_svg, "改单元格后预览 SVG 应变化")
        self.goto_step(page, 4)
        page.wait_for_timeout(400)
        summary = page.locator('[data-wizard-confirm]').inner_text()
        # 3 行中 1 行缺失 → 预计画出 2 行（bar 按分类聚合，缺失行排除）
        self.assertTrue(("2 行" in summary) or ("排除" in summary),
                        "第4步统计应基于新数据：%r" % summary[:200])
        page.context.close()

    def test_11c_scroll_and_focus_preserved(self):
        """11c：>60 行 CSV，展开更多后改靠下的格子，滚动位置与焦点保留。"""
        rows = "".join("g%d,%d\n" % (i, i + 0.5) for i in range(120))
        csv = self._write_csv("editc.csv", "grp,val\n" + rows)
        page = self.open_page(1024, 689)
        self.open_wizard(page, csv)
        page.wait_for_selector("[data-wizard-showmore]", timeout=10000)
        page.locator("[data-wizard-showmore]").click()
        page.wait_for_timeout(400)
        # 滚动表格到下方
        page.evaluate(
            "var w=document.querySelector('.dw-table-wrap');"
            "if(w){w.scrollTop=w.scrollHeight;}")
        page.wait_for_timeout(200)
        # 改第 80 行（0 基）的 val；scroll_into_view 会合法改变滚动，
        # 因此在编辑提交前（格子已定位）重新采样「重建前」的滚动位置。
        cell = self._cell(page, 80, "val")
        cell.scroll_into_view_if_needed()
        page.wait_for_timeout(200)
        st_before = page.evaluate(
            "var w=document.querySelector('.dw-table-wrap');"
            "w ? w.scrollTop : -1")
        cell.dblclick()
        page.wait_for_selector(".dw-cell-input", timeout=5000)
        page.keyboard.type("777")
        page.keyboard.press("Enter")
        page.wait_for_timeout(500)
        st_after = page.evaluate(
            "var w=document.querySelector('.dw-table-wrap');"
            "w ? w.scrollTop : -1")
        self.assertLessEqual(abs(st_after - st_before), 2,
                             "重建后 scrollTop 应保留：before=%s after=%s" % (st_before, st_after))
        # 焦点回到该格
        focused = page.evaluate(
            "document.activeElement && document.activeElement.getAttribute"
            " ? document.activeElement.getAttribute('data-cell-row') : null")
        self.assertEqual(focused, "80", "焦点应回到刚编辑的格子")
        page.context.close()

    def test_12_create_after_edit_provenance(self):
        """12：编辑后创建 → inline 为新值；sha256 同原文件；manual_edits 正确；
        指纹关系正确；历史恰好一条；撤销后图表消失。"""
        csv = self._write_csv("edit2.csv", "grp,val\nA,1.5\nB,2.5\nC,3.5\n")
        page = self.open_page(1024, 689)
        self.open_wizard(page, csv)
        page.wait_for_selector('td[data-cell-row="0"]', timeout=10000)
        self._edit_cell(page, 0, "val", "9.5", "enter")
        h0 = len(page.evaluate(self.HISTORY_JS))
        self.goto_step(page, 4)
        self.create_via_footer(page)
        self.wait_overlays(page, 0, timeout=20000)
        charts = page.evaluate(self.CHARTS_JS)
        self.assertEqual(len(charts), 1)
        ch = charts[0]
        # inline 含新值 9.5
        self.assertIn(9.5, [r[1] for r in ch["inline"]["rows"]])
        si = ch["source_info"] or {}
        self.assertTrue(si.get("sha256"), "source_info.sha256 应存在")
        me = si.get("manual_edits") or {}
        self.assertEqual(me.get("count"), 1)
        cell0 = (me.get("cells") or [{}])[0]
        self.assertEqual(cell0.get("row"), 0)
        self.assertEqual(cell0.get("column"), "val")
        self.assertEqual(cell0.get("from"), 1.5)
        self.assertEqual(cell0.get("to"), 9.5)
        self.assertTrue((si.get("value_fingerprint") or {}).get("sha256"))
        self.assertTrue((me.get("parsed_value_fingerprint") or {}).get("sha256"))
        hist = page.evaluate(self.HISTORY_JS)
        self.assertEqual(len(hist), h0 + 1, "必须恰好一条新历史")
        # 第二次导入同文件不改 → parsed_value_fingerprint 应等于其 value_fingerprint
        self.open_wizard(page, csv)
        page.wait_for_selector('td[data-cell-row="0"]', timeout=10000)
        # R3 标签页：画布非空时默认「新建画布标签页」；本用例断言同画布
        # 两张图，显式选「放到当前画布」再创建
        self.goto_step(page, 3)
        page.locator('input[name="wizard-place"]').nth(1).check()
        page.wait_for_timeout(200)
        self.goto_step(page, 4)
        self.create_via_footer(page)
        self.wait_overlays(page, 0, timeout=20000)
        charts2 = page.evaluate(self.CHARTS_JS)
        self.assertEqual(len(charts2), 2)
        si2 = charts2[1]["source_info"] or {}
        self.assertEqual(si2.get("sha256"), si.get("sha256"),
                         "同一文件 sha256 应相同")
        self.assertNotIn("manual_edits", si2, "无修改导入不应有 manual_edits")
        self.assertEqual(
            (me.get("parsed_value_fingerprint") or {}).get("sha256"),
            (si2.get("value_fingerprint") or {}).get("sha256"),
            "parsed_value_fingerprint 应等于未修改导入的 value_fingerprint")
        self.assertNotEqual(
            (si.get("value_fingerprint") or {}).get("sha256"),
            (si2.get("value_fingerprint") or {}).get("sha256"),
            "修改后 value_fingerprint 应不同")
        page.context.close()

    def test_13_revert_clears_edits(self):
        """13：改回原值 → 修改清单为空；「全部还原」同理。"""
        csv = self._write_csv("edit3.csv", "grp,val\nA,1.5\nB,2.5\nC,3.5\n")
        page = self.open_page(1024, 689)
        self.open_wizard(page, csv)
        page.wait_for_selector('td[data-cell-row="0"]', timeout=10000)
        self._edit_cell(page, 0, "val", "9.5", "enter")
        self.assertEqual(len(page.evaluate(self.WIZ_JS)["edits"]), 1)
        # 改回原值 1.5
        self._edit_cell(page, 0, "val", "1.5", "enter")
        page.wait_for_timeout(300)
        self.assertEqual(len(page.evaluate(self.WIZ_JS)["edits"]), 0,
                         "改回原值后修改记录应移除")
        self.assertEqual(page.locator("[data-wizard-edits-count]").count(), 0)
        # 再改一格后用「全部还原」
        self._edit_cell(page, 1, "val", "8.8", "enter")
        self.assertEqual(len(page.evaluate(self.WIZ_JS)["edits"]), 1)
        page.locator("[data-wizard-revert-all]").click()
        page.wait_for_timeout(400)
        self.assertEqual(len(page.evaluate(self.WIZ_JS)["edits"]), 0)
        page.context.close()

    def test_14_kind_flip_on_edit(self):
        """14：数值列混一个 "abc" → 徽标「文本」；改成数字后徽标「数值」，
        且 handle.data() 与徽标一致。"""
        csv = self._write_csv("edit4.csv", "name,val\nA,1\nB,abc\nC,3\n")
        page = self.open_page(1024, 689)
        self.open_wizard(page, csv)
        page.wait_for_selector('td[data-cell-row="1"]', timeout=10000)
        # val 列徽标应为「文本」
        badge = page.locator(
            '.dw-table th[data-col], th:has-text("val") .dw-badge-num, '
            'th:has-text("val") .dw-badge-text')
        # 更直接：找 val 列头的徽标文字
        th = page.locator(".dw-table thead th").filter(has_text="val")
        self.assertIn("文本", th.inner_text(), "含 abc 的列应为「文本」")
        # 把 B 行 val 的 abc 改成 5
        self._edit_cell(page, 1, "val", "5", "enter")
        page.wait_for_timeout(400)
        th2 = page.locator(".dw-table thead th").filter(has_text="val")
        self.assertIn("数值", th2.inner_text(), "改成数字后应为「数值」")
        wiz = page.evaluate(self.WIZ_JS)
        # handle.data() 中该格为数字 5
        d = wiz["data"]
        self.assertEqual(d["rows"][1][1], 5)
        page.context.close()

    def test_15_no_edit_no_provenance_keys(self):
        """15：不做任何修改导入 → source_info 不含 manual_edits / parse_options。"""
        csv = self._write_csv("noedit.csv", "grp,val\nA,1.5\nB,2.5\nC,3.5\n")
        page = self.open_page(1024, 689)
        self.open_wizard(page, csv)
        page.wait_for_selector('td[data-cell-row="0"]', timeout=10000)
        page.locator("[data-wizard-quick]").click()
        self.wait_overlays(page, 0, timeout=20000)
        charts = page.evaluate(self.CHARTS_JS)
        self.assertEqual(len(charts), 1)
        si = charts[0]["source_info"] or {}
        self.assertNotIn("manual_edits", si)
        self.assertNotIn("parse_options", si)
        page.context.close()

    def test_16_decimal_comma_parse_options(self):
        """16：分号+小数逗号 → 提示条、y 徽标「文本」；点应用 → y「数值」、
        数字写法=逗号是小数点；创建后 inline 数值、parse_options 正确、sha256 原样。"""
        csv = self._write_csv("dec.csv", "x;y\n1;3,14\n2;2,5\n")
        page = self.open_page(1024, 689)
        self.open_wizard(page, csv)
        page.wait_for_selector("[data-wizard-parse-hint]", timeout=10000)
        hint = page.locator("[data-wizard-parse-hint]").inner_text()
        self.assertIn("逗号作小数点", hint)
        # y 徽标初始「文本」
        thy = page.locator(".dw-table thead th").filter(has_text="y")
        self.assertIn("文本", thy.inner_text())
        # 点「按「逗号是小数点」读取」
        page.locator('[data-parse-apply="comma_decimal"]').click()
        page.wait_for_timeout(600)
        thy2 = page.locator(".dw-table thead th").filter(has_text="y")
        self.assertIn("数值", thy2.inner_text(), "应用后 y 应为「数值」")
        wiz = page.evaluate(self.WIZ_JS)
        self.assertEqual(wiz["parse"]["numberFormat"], "comma_decimal")
        # 创建
        self.goto_step(page, 4)
        self.create_via_footer(page)
        self.wait_overlays(page, 0, timeout=20000)
        charts = page.evaluate(self.CHARTS_JS)
        self.assertEqual(len(charts), 1)
        inline = charts[0]["inline"]
        # y 列（第 2 列）应为数值
        self.assertIsInstance(inline["rows"][0][1], (int, float))
        self.assertAlmostEqual(inline["rows"][0][1], 3.14)
        si = charts[0]["source_info"] or {}
        self.assertEqual(si.get("parse_options"),
                         {"delimiter": ";", "number_format": "comma_decimal"})
        self.assertTrue(si.get("sha256"), "sha256 应为原始字节哈希")
        self.assertNotIn("manual_edits", si)
        page.context.close()

    def test_16b_unchanged_edit_in_decimal_mode(self):
        """16b：逗号是小数点模式下，双击数值格不改直接 Enter → 无修改、仍「数值」。"""
        csv = self._write_csv("dec2.csv", "x;y\n1;3,14\n2;2,5\n")
        page = self.open_page(1024, 689)
        self.open_wizard(page, csv)
        page.wait_for_selector('[data-parse-apply="comma_decimal"]', timeout=10000)
        page.locator('[data-parse-apply="comma_decimal"]').click()
        page.wait_for_timeout(600)
        # 此时 y 列已是数值；双击 y 第 0 行（显示 3.14）不改直接 Enter
        self._edit_cell(page, 0, "y", None, "enter")
        page.wait_for_timeout(400)
        self.assertEqual(len(page.evaluate(self.WIZ_JS)["edits"]), 0,
                         "未改动提交不应产生修改记录")
        thy = page.locator(".dw-table thead th").filter(has_text="y")
        self.assertIn("数值", thy.inner_text())
        page.context.close()

    def test_17_parse_change_confirm_cancel(self):
        """17：有 1 处修改时改数字写法 → 确认框；取消后修改仍在、下拉恢复。"""
        csv = self._write_csv("dec3.csv", "x;y\n1;3,14\n2;2,5\n")
        page = self.open_page(1024, 689)
        self.open_wizard(page, csv)
        page.wait_for_selector('td[data-cell-row="0"]', timeout=10000)
        # 先改单元格（x 列第 0 行：1 → 7）
        self._edit_cell(page, 0, "x", "7", "enter")
        self.assertEqual(len(page.evaluate(self.WIZ_JS)["edits"]), 1)
        # 改数字写法下拉 → 有修改 → 应弹确认框（第二个 overlay）
        page.locator('[data-parse-numberformat]').select_option("comma_decimal")
        page.wait_for_timeout(400)
        self.wait_overlays(page, 2, timeout=5000)
        # 点取消（确认框在最上层 overlay）
        cancel = page.locator(".ui-modal-overlay").last.locator(
            ".ui-modal-footer button").filter(has_text="取消")
        box = cancel.bounding_box()
        self.assertIsNotNone(box, "确认框缺少「取消」")
        page.mouse.click(box["x"] + box["width"] / 2,
                         box["y"] + box["height"] / 2)
        page.wait_for_timeout(500)
        self.wait_overlays(page, 1, timeout=5000)
        # 修改仍在、下拉恢复 plain
        self.assertEqual(len(page.evaluate(self.WIZ_JS)["edits"]), 1,
                         "取消后修改应保留")
        self.assertEqual(page.evaluate(self.WIZ_JS)["parse"]["numberFormat"],
                         "plain", "取消后下拉应恢复原值")
        page.context.close()

    def test_18_no_parse_row_for_excel_and_json(self):
        """18：Excel 与 JSON 导入没有「读取方式」行。"""
        # JSON：粘贴/文件导入 .json → parseJSON，无 parse 接缝
        js = self._write_csv("t.json",
            '{"columns":["x","y"],"rows":[[1,2],[3,4]]}')
        page = self.open_page(1024, 689)
        self.open_wizard(page, js)
        page.wait_for_timeout(600)
        self.assertEqual(page.locator("[data-wizard-parse]").count(), 0,
                         "JSON 导入不应有「读取方式」行")
        page.context.close()
        # Excel
        if self.xlsx_path:
            page2 = self.open_page(1024, 689)
            with page2.expect_file_chooser() as fc_info:
                self.import_button(page2, "导入数据").click()
            fc_info.value.set_files(self.xlsx_path)
            page2.wait_for_selector(".ui-modal", timeout=30000)
            cont = page2.locator(".ui-modal-footer button").filter(has_text="继续")
            box = cont.bounding_box()
            page2.mouse.click(box["x"] + box["width"] / 2,
                              box["y"] + box["height"] / 2)
            page2.wait_for_selector(".dw-modal", timeout=20000)
            page2.wait_for_timeout(500)
            self.assertEqual(page2.locator("[data-wizard-parse]").count(), 0,
                             "Excel 导入不应有「读取方式」行")
            page2.context.close()

    def test_20_modal_keys_title_input_scope(self):
        """20：收窄 data-modal-keys——标题框内 Enter 触发主按钮（下一步），
        改过标题后标题框内 Esc 出「放弃本次导入设置？」确认；
        单元格编辑 input 自带 data-modal-keys=own，Enter/Esc 仍自理（test_11 覆盖）。"""
        csv = self._write_csv("keys1.csv", "x,y\n1,2\n3,4\n")
        page = self.open_page(1024, 689)
        self.open_wizard(page, csv)
        # (a) 第 3 步标题输入框聚焦后按 Enter → 触发当前主按钮进入第 4 步
        self.goto_step(page, 3)
        title = page.locator('.dw-title')
        title.click()
        page.wait_for_timeout(200)
        page.keyboard.press("Enter")
        page.wait_for_timeout(400)
        self.assertEqual(
            page.locator(".dw-stepbtn-on").get_attribute("data-step-btn"), "4",
            "标题框内 Enter 应触发主按钮进入第 4 步")
        # (b) 回第 3 步改标题 → 焦点仍在标题框按 Esc → dirty 确认框
        self.goto_step(page, 3)
        title = page.locator('.dw-title')
        title.click()
        page.keyboard.type("新标题")
        page.wait_for_timeout(200)
        page.keyboard.press("Escape")
        page.wait_for_timeout(400)
        self.wait_overlays(page, 2, timeout=5000)
        self.assertIn("放弃本次导入设置",
                      page.evaluate(TOP_OVERLAY_TEXT_JS))
        page.context.close()

    def _open_instrument(self, page, path, drop=False):
        if drop:
            raw = Path(path).read_bytes()
            payload = {
                "name": Path(path).name,
                "base64": base64.b64encode(raw).decode("ascii")
            }
            page.evaluate(r"""spec => {
              const raw = atob(spec.base64);
              const bytes = new Uint8Array(raw.length);
              for (let i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i);
              const dt = new DataTransfer();
              dt.items.add(new File([bytes], spec.name, {type: "application/octet-stream"}));
              window.dispatchEvent(new DragEvent("drop", {
                bubbles: true, cancelable: true, dataTransfer: dt
              }));
            }""", payload)
        else:
            with page.expect_file_chooser() as chooser:
                self.import_button(page, "导入数据").click()
            chooser.value.set_files(str(path))
        try:
            page.wait_for_selector(
                '.dw-step[data-step="instrument"]:not([hidden])', timeout=10000)
        except Exception:
            self.fail("instrument flow did not open: " +
                      page.locator("body").inner_text()[-1200:] +
                      " toast=" + page.locator("#toast-root").inner_text())

    def _finish_instrument(self, page):
        page.locator('[data-wizard-action="next"]').click()
        page.wait_for_function(
            "document.querySelector('.dw-stepbtn-on') && "
            "document.querySelector('.dw-stepbtn-on').dataset.stepBtn === '2'",
            timeout=10000)
        self.goto_step(page, 5)
        page.locator('[data-wizard-action="create"]').click()
        page.wait_for_function("() => !document.querySelector('.dw-modal')",
                               timeout=30000)
        # GC-MS imports show a non-blocking offer toast (legacy versions used a
        # modal); dismiss any offer modal/toast if present without blocking non-MS tests.
        offer = page.locator('#modal-root > .ui-modal-overlay',
                             has_text='GC-MS 数据已导入')
        while offer.count():
            offer.last.locator('.ui-modal-close').click()
            page.wait_for_timeout(150)
        offer_toast = page.get_by_test_id('ms-offer-toast')
        if offer_toast.count():
            offer_toast.get_by_role('button', name='稍后', exact=True).click()
        try:
            self.wait_overlays(page, 0, timeout=10000)
        except Exception:
            self.fail("instrument chart create did not close the wizard: " +
                      page.locator(".ui-modal-overlay").last.inner_text()[-800:] +
                      " toast=" + page.locator("#toast-root").inner_text())

    def test_21_vamas_multiregion_instrument_flow_and_screenshots(self):
        path = INSTRUMENT_FIXTURES / "vamas_4899130_3rd.vms"
        page = self.open_page(1280, 900)
        self._open_instrument(page, path)
        blocks = page.locator('[data-instrument-block]').count()
        self.assertGreaterEqual(blocks, 2, "VAMAS 验收样本应包含多个 region")
        self.assertEqual(
            page.locator('[data-xps-charge-status="not-stated"]').inner_text(),
            "未做荷电校正")
        self.assertTrue(page.locator(
            'input[name="instrument-layout"][value="each"]').is_checked())
        shots = ROOT / "docs" / "optimization" / "instruments" / "shots"
        shots.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(shots / "phase2-instrument-step.png"), full_page=True)
        self._finish_instrument(page)
        charts = page.evaluate("""() => App.doc.elements
          .filter(el => el && el.type === 'chart')
          .map(el => ({chart: el.chart, parent: el.parent_id, name: el.name}))""")
        self.assertEqual(len(charts), blocks, "每个选中 XPS region 应生成一张图")
        import re
        self.assertTrue(all(chart["name"] == re.sub(
            r"^([A-Z][a-z]?)\s*(\d+[spdf])$", r"\1 \2",
            chart["chart"]["data"]["source_info"]["block_label"], flags=re.I)
            for chart in charts))
        self.assertTrue(all(page.evaluate(
            "(id) => App.doc.elements.find(el => el && el.id === id).name",
            chart["parent"]) == chart["name"] for chart in charts))
        self.assertTrue(all(chart["chart"]["axes"].get("title") == chart["name"]
                            for chart in charts))
        self.assertTrue(all(chart["chart"]["characterization"]["x_reverse"] for chart in charts))
        self.assertTrue(all("eV" in chart["chart"]["axes"]["xLabel"] for chart in charts))
        self.assertTrue(all(chart["chart"]["mapping"].get("x") for chart in charts))
        self.assertTrue(all(chart["chart"]["data"]["source_info"]["instrument"]["format_id"]
                            == "vamas" for chart in charts))
        self.assertTrue(all(chart["chart"]["data"]["source_info"].get("block_id")
                            for chart in charts))
        panels = page.evaluate(
            "() => App.doc.elements.filter(el => el && el.type === 'panel').length")
        self.assertGreaterEqual(panels, 1)
        page.screenshot(path=str(shots / "phase2-xps-figures.png"), full_page=True)
        page.context.close()

    def test_22_gamry_eis_instrument_chart(self):
        path = INSTRUMENT_FIXTURES / "gamry_7245929.DTA"
        page = self.open_page(1280, 900)
        self._open_instrument(page, path)
        self.assertTrue(page.locator(
            'input[name="instrument-layout"][value="overlay"]').is_checked())
        self._finish_instrument(page)
        chart = page.evaluate("""() => {
          const el = App.doc.elements.find(item => item && item.type === 'chart');
          return el && el.chart;
        }""")
        self.assertIsNotNone(chart)
        self.assertEqual(chart["characterization"]["technique"], "EIS Nyquist")
        self.assertTrue(chart["characterization"]["equal_aspect"])
        self.assertIn("Z′", chart["axes"]["xLabel"])
        self.assertIn("−Z″", chart["axes"]["yLabel"])
        self.assertRegex(chart["mapping"]["y"], r"(?:−|-)(?:Z|Im)")
        self.assertEqual(chart["data"]["source_info"]["instrument"]["format_id"], "gamry_dta")
        shots = ROOT / "docs" / "optimization" / "instruments" / "shots"
        shots.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(shots / "phase2-eis-figure.png"), full_page=True)
        page.context.close()

    def test_23_netzsch_tga_instrument_chart(self):
        path = INSTRUMENT_FIXTURES / "netzsch_4958743.txt"
        page = self.open_page(1280, 900)
        self._open_instrument(page, path)
        self._finish_instrument(page)
        chart = page.evaluate("""() => {
          const el = App.doc.elements.find(item => item && item.type === 'chart');
          return el && el.chart;
        }""")
        self.assertIsNotNone(chart)
        self.assertEqual(chart["characterization"]["technique"], "DSC")
        self.assertTrue(chart["mapping"]["x"].startswith("Temp. ("))
        self.assertTrue(chart["mapping"]["y"].startswith("Mass ("))
        self.assertIn("C", chart["axes"]["xLabel"])
        self.assertIn("%", chart["axes"]["yLabel"])
        self.assertEqual(chart["data"]["source_info"]["instrument"]["format_id"], "netzsch_text")
        page.context.close()

    def test_24_neware_ndax_drop_instrument_chart(self):
        path = INSTRUMENT_FIXTURES / "neware_14205654.ndax"
        page = self.open_page(1280, 900)
        self._open_instrument(page, path, drop=True)
        self.assertEqual(
            page.locator('.dw-step[data-step="instrument"] [data-instrument-block]').count(), 1)
        self._finish_instrument(page)
        chart = page.evaluate("""() => {
          const el = App.doc.elements.find(item => item && item.type === 'chart');
          return el && el.chart;
        }""")
        self.assertIsNotNone(chart)
        self.assertEqual(chart["mapping"]["x"], "Record Index")
        self.assertEqual(chart["mapping"]["y"], "Voltage (V)")
        self.assertEqual(chart["axes"]["yLabel"], "Voltage (V)")
        self.assertEqual(chart["data"]["source_info"]["instrument"]["format_id"], "neware_ndax")
        page.context.close()

    def test_25_ordinary_tables_and_unknown_binary_keep_expected_routes(self):
        page = self.open_page(1024, 689)
        requests = []
        page.on("request", lambda request: requests.append(request.url))
        self.open_wizard(page, self.csv_path)
        self.assertTrue(any("/api/instrument/detect" in url for url in requests),
                        "CSV 检测应允许识别电池仪器导出")
        self.assertEqual(page.locator('[data-step="instrument"]').count(), 0,
                         "普通 CSV 未命中 reader 时仍走原导入流程")
        page.locator(".ui-modal-overlay").last.locator(".ui-modal-close").click()
        self.wait_overlays(page, 0)

        if self.xlsx_path:
            with page.expect_file_chooser() as chooser:
                self.import_button(page, "导入数据").click()
            chooser.value.set_files(self.xlsx_path)
            page.wait_for_selector('[data-role="spreadsheet-dialog"]', timeout=30000)
            self.assertTrue(any("/api/instrument/detect" in url for url in requests))
            self.assertTrue(any("/api/import-spreadsheet" in url for url in requests))
            self.assertEqual(page.locator('[data-step="instrument"]').count(), 0)
            page.locator(".ui-modal-footer button").filter(has_text="取消").click()
            self.wait_overlays(page, 0)

        unknown = Path(self.fixtures) / "mystery-instrument.bin"
        unknown.write_bytes(b"\x00\x01\x02\x03unknown instrument payload")
        with page.expect_file_chooser() as chooser:
            self.import_button(page, "导入数据").click()
        chooser.value.set_files(str(unknown))
        page.wait_for_function(
            "() => document.querySelector('#toast-root') && "
            "document.querySelector('#toast-root').textContent"
            ".includes('无法识别为已支持的仪器格式')",
            timeout=10000)
        self.assertIn("已尝试", page.locator("#toast-root").inner_text())
        page.context.close()

    def test_26_peak_fit_vamas_template_drag_fit_export_undo(self):
        from collections import Counter
        from io import BytesIO
        from PIL import Image

        path = INSTRUMENT_FIXTURES / "vamas_4899130_3rd.vms"
        page = self.open_page(1280, 900)
        console_errors = []
        page.on("console", lambda message: console_errors.append(message.text)
                if message.type == "error" else None)
        page.on("pageerror", lambda error: console_errors.append(str(error)))
        self._open_instrument(page, path)
        self._finish_instrument(page)
        chart = page.evaluate("""() => App.doc.elements.find(el =>
          el && el.type === 'chart' && /C\\s*1s/i.test(el.name || ''))""")
        self.assertIsNotNone(chart, "VAMAS fixture must expose a C 1s chart")
        chart_id = chart["id"]
        page.locator("#tab-layers").click()
        page.locator('.layer-row[data-id="%s"]' % chart_id).click()
        page.locator("#tab-props").click()
        page.get_by_role("button", name="分峰拟合", exact=True).click()
        page.wait_for_selector('[data-testid="peak-fit-dialog"]', timeout=10000)
        shots = ROOT / "docs" / "optimization" / "instruments" / "shots"
        shots.mkdir(parents=True, exist_ok=True)
        page.locator('[data-testid="peak-fit-template"]').select_option("xps-c1s-carbon")
        preview_box = page.locator('[data-testid="peak-fit-preview"]').bounding_box()
        self.assertIsNotNone(preview_box, "SVG preview is visible")
        self.assertGreater(preview_box["width"], 500)
        self.assertGreater(preview_box["height"], 400)
        self.assertEqual(page.locator(".peak-fit-table thead th").count(), 14)
        component_box = page.locator('[data-testid="peak-fit-components"]').bounding_box()
        self.assertIsNotNone(component_box, "component table section is visible")
        self.assertGreater(component_box["width"], 900)
        aligned = page.evaluate("""() => {
          const heads = [...document.querySelectorAll('.peak-fit-table thead th')];
          const cells = [...document.querySelector(
            '.peak-fit-table tbody .peak-fit-component-row').children];
          return heads.length === 14 && cells.length === 14 &&
            heads.every((head, index) =>
              Math.abs(head.getBoundingClientRect().left -
                cells[index].getBoundingClientRect().left) < 8);
        }""")
        self.assertTrue(aligned, "component table header aligns with its editable columns")
        self.assertTrue(page.locator('[data-testid="peak-fit-charge-on"]').is_checked())
        self.assertAlmostEqual(float(page.locator(
            '[data-testid="peak-fit-charge-measured"]').input_value()), 291.5, places=1)
        self.assertAlmostEqual(float(page.locator(
            '[data-testid="peak-fit-charge-delta"]').inner_text().split("=")[1]
            .replace("eV", "").strip()), -6.7, places=1)
        page.locator('[data-testid="peak-fit-charge-siblings"]').check()
        marker = page.locator('[data-testid="peak-fit-center-0"]')
        box = marker.bounding_box()
        self.assertIsNotNone(box, "template peak center marker is visible")
        start_x = box["x"] + box["width"] / 2
        start_y = box["y"] + box["height"] / 2
        page.mouse.move(start_x, start_y)
        page.mouse.down()
        page.mouse.move(start_x + 3, start_y, steps=2)
        page.mouse.up()
        page.get_by_role("button", name="重新拟合", exact=True).click()
        try:
            page.wait_for_function(
                "() => document.querySelector('.peak-fit-stats').textContent.includes('R²')",
                timeout=10000)
        except Exception as exc:
            self.fail("peak fit did not complete: status=%r errors=%r exception=%s" % (
                page.locator(".peak-fit-status").inner_text(), console_errors, exc))
        page.screenshot(path=str(shots / "phase3b-dialog-after-fit.png"), full_page=True)
        r2_text = page.locator(".peak-fit-stats").inner_text()
        r2 = float(r2_text.split("R²", 1)[1].split("·", 1)[0].strip())
        self.assertGreaterEqual(r2, 0.98, r2_text)
        result_rows = page.locator(".peak-fit-results tbody tr").all()
        reference_ranges = [(284.3, 284.8), (284.8, 285.4), (286.1, 286.8),
                            (287.4, 288.1), (288.5, 289.3), (290.3, 291.8)]
        for row, bounds in zip(result_rows, reference_ranges):
            center = float(row.locator("td").nth(1).inner_text())
            self.assertGreaterEqual(center, bounds[0] - 0.01)
            self.assertLessEqual(center, bounds[1] + 0.01)
        page.locator(".ui-modal-footer button").filter(has_text="确认并写入图表").click()
        try:
            page.wait_for_selector('[data-testid="peak-fit-dialog"]', state="detached", timeout=5000)
        except Exception as exc:
            self.fail("fit confirmation did not commit: status=%r toast=%r errors=%r exception=%s" % (
                page.locator(".peak-fit-status").inner_text(),
                page.locator("#toast-root").inner_text(), console_errors, exc))
        result = page.evaluate("""id => {
          const el = App.doc.elements.find(item => item && item.id === id);
          return el && el.chart;
        }""", chart_id)
        self.assertEqual(result["fit"]["schema"], "peak-fit/1")
        self.assertTrue(result["fit"]["spec"]["expressions"])
        self.assertTrue(result["fit"]["spec"]["rule_cards"])
        self.assertIn("regionSNR", result["fit"]["result"]["quality"])
        self.assertAlmostEqual(result["fit"]["spec"]["charge_correction"]["shift"], -6.7, places=1)
        self.assertAlmostEqual(
            result["fit"]["spec"]["charge_correction"]["measured_position_eV"], 291.5, places=1)
        self.assertGreaterEqual(result["fit"]["result"]["r_squared"], 0.98)
        self.assertEqual(result["data"]["source_info"]["instrument"]["charge_correction"]
                         ["reference_component"], "C–C / C–H (sp³)")
        satellite = result["fit"]["components"][-1]
        self.assertLess(satellite["area_percent"], 0.1)
        self.assertEqual(satellite["bounds_hit"], [])
        self.assertTrue(result["fit"]["spec"]["components"][-1]["center"]["fixed"])
        siblings = page.evaluate("""id => {
          const current = App.doc.elements.find(el => el && el.id === id);
          const sha = current.chart.data.source_info.sha256;
          return App.doc.elements.filter(el => el && el.type === 'chart' &&
            el.id !== id && el.chart.data.source_info &&
            el.chart.data.source_info.sha256 === sha);
        }""", chart_id)
        for sibling in siblings:
            self.assertAlmostEqual(
                sibling["chart"]["data"]["source_info"]["instrument"]["charge_correction"]["shift"],
                -6.7, places=1)
        for component in result["fit"]["components"]:
            self.assertTrue(isinstance(component["bounds_hit"], list))
        self.assertTrue(any(name.startswith("Component: ")
                            for name in result["data"]["inline"]["columns"]))
        self.assertTrue(result["presentation"]["plot"]["componentFill"])
        self.assertEqual(result["characterization"]["fit_source"], "fitted_in_app")
        self.assertEqual(result["data"]["source_info"]["instrument"]["format_id"], "vamas")

        page.locator("#tab-layers").click()
        page.locator('.layer-row[data-id="%s"]' % chart_id).click()
        page.locator("#tab-props").click()
        page.get_by_role("button", name="分峰拟合", exact=True).click()
        page.wait_for_selector('[data-testid="peak-fit-dialog"]', timeout=10000)
        self.assertIn("区域 SNR", page.locator(".peak-fit-stats").inner_text())
        self.assertTrue(page.locator('[data-testid="peak-fit-rules"]').inner_text())
        page.locator(".peak-fit-modal .ui-modal-close").click()
        page.wait_for_selector('[data-testid="peak-fit-dialog"]', state="detached", timeout=5000)

        png_url = page.evaluate("""async () => {
          const blob = await FigExport.toRasterBlob(App.doc, {format: 'png', dpi: 96});
          return await new Promise((resolve, reject) => {
            const reader = new FileReader();
            reader.onload = () => resolve(reader.result);
            reader.onerror = reject;
            reader.readAsDataURL(blob);
          });
        }""")
        raw = base64.b64decode(png_url.split(",", 1)[1])
        (shots / "phase3b-exported-figure.png").write_bytes(raw)
        image = Image.open(BytesIO(raw)).convert("RGB")
        colors = Counter(image.getdata())
        self.assertGreater(
            max((count for color, count in colors.items()
                 if max(color) - min(color) > 45 and min(color) > 25), default=0),
            100, "PNG should contain filled, colored fitted-component areas")
        page.screenshot(path=str(shots / "phase3b-final-figure.png"), full_page=True)
        page.keyboard.press("Control+z")
        page.wait_for_function("""id => {
          const el = App.doc.elements.find(item => item && item.id === id);
          return el && !el.chart.fit &&
            !el.chart.data.inline.columns.includes('Envelope');
        }""", arg=chart_id, timeout=15000)
        page.context.close()

    def test_27_bet_single_block_uses_instrument_wizard(self):
        fixture = (ROOT / "docs" / "optimization" / "instruments" / "fixtures" /
                   "pygaps_Micromeritics_Sample_C.xls")
        if not fixture.is_file():
            self.skipTest("缺少 Micromeritics .xls 仪器样本")
        page = self.open_page(1280, 900)
        self._open_instrument(page, fixture)
        page.wait_for_selector('[data-step="instrument"]', timeout=20000)
        self._finish_instrument(page)
        chart = page.evaluate("""() => App.doc.elements.find(el =>
          el && el.type === 'chart' && el.chart.data.source_info &&
          el.chart.data.source_info.instrument.format_id === 'micromeritics_xls')""")
        self.assertIsNotNone(chart)
        self.assertEqual(chart["chart"]["chartType"], "line")
        self.assertTrue(chart["chart"]["mapping"].get("x"))
        self.assertTrue(chart["chart"]["mapping"].get("y"))
        self.assertIsNone(chart["chart"]["mapping"].get("group"))
        page.context.close()

    def test_29_bet_adsorption_desorption_are_overlaid(self):
        fixture = (ROOT / "docs" / "optimization" / "instruments" / "fixtures" /
                   "pygaps_isotherm.aif")
        if not fixture.is_file():
            self.skipTest("缺少 AIF 吸附/脱附仪器样本")
        page = self.open_page(1280, 900)
        self._open_instrument(page, fixture)
        page.wait_for_selector('[data-step="instrument"]', timeout=20000)
        self._finish_instrument(page)
        charts = page.evaluate("""() => App.doc.elements.filter(el =>
          el && el.type === 'chart' && el.chart.data.source_info &&
          el.chart.data.source_info.instrument.format_id === 'aif_adsorption')""")
        self.assertEqual(len(charts), 1)
        chart = charts[0]
        self.assertEqual(chart["chart"]["mapping"].get("group"), "Block")
        group = chart["chart"]["mapping"]["group"]
        index = chart["chart"]["data"]["inline"]["columns"].index(group)
        labels = {row[index] for row in chart["chart"]["data"]["inline"]["rows"]}
        self.assertEqual(len(labels), 2)
        self.assertGreater(chart["transform"]["w"], 10)
        doc_path = (Path(tempfile.gettempdir()) / "fig_e2e" / "phase4" /
                    "aif_wizard_doc.json")
        doc_path.parent.mkdir(parents=True, exist_ok=True)
        doc_path.write_text(json.dumps(page.evaluate("() => App.doc"),
                                       ensure_ascii=False), encoding="utf-8")
        page.context.close()

    def test_30_micromeritics_text_multiblock_exports(self):
        fixture = INSTRUMENT_FIXTURES / "micromeritics_text_cheminfo.csv"
        page = self.open_page(1280, 900)
        self._open_instrument(page, fixture)
        self._finish_instrument(page)
        charts = page.evaluate("""() => App.doc.elements.filter(el =>
          el && el.type === 'chart' && el.chart.data.source_info &&
          el.chart.data.source_info.instrument.format_id === 'micromeritics_text')
          .map(el => ({id: el.id, chart: el.chart}))""")
        self.assertEqual(len(charts), 2)
        self.assertEqual({item["chart"]["chartType"] for item in charts}, {"line"})
        exports = page.evaluate("""async charts => {
          const result = {};
          for (const chart of charts) {
            for (const format of ['png', 'svg', 'pdf']) {
              const response = await fetch('/api/export', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({
                  doc: App.doc, format, dpi: 300, panel_id: chart.id
                })
              });
              result[chart.id + ':' + format] = response.ok;
              await response.arrayBuffer();
            }
          }
          return result;
        }""", charts)
        self.assertEqual(set(exports.values()), {True})
        page.context.close()

    def test_31_opus_defaults_to_primary_processed_spectrum(self):
        fixture = INSTRUMENT_FIXTURES / "bruker_opus_brukeropus.0"
        page = self.open_page(1280, 900)
        self._open_instrument(page, fixture)
        checked = page.locator("[data-instrument-block]:checked").evaluate_all(
            "(nodes) => nodes.map(node => node.getAttribute('data-instrument-block'))")
        self.assertEqual(checked, ["absorbance"])
        self._finish_instrument(page)
        charts = page.evaluate("""() => App.doc.elements.filter(el =>
          el && el.type === 'chart' && el.chart.data.source_info &&
          el.chart.data.source_info.instrument.format_id === 'bruker_opus')""")
        self.assertEqual(len(charts), 1)
        self.assertEqual(charts[0]["chart"]["data"]["source_info"]["block_id"], "absorbance")
        page.context.close()

        page = self.open_page(1280, 900)
        self._open_instrument(page, fixture)
        for checkbox in page.locator("[data-instrument-block]").all():
            if not checkbox.is_checked():
                checkbox.check()
        self._finish_instrument(page)
        grid = page.evaluate("""() => {
          const panels = App.doc.elements.filter(el =>
            el && el.type === 'panel' && el.parent_id);
          const layout = Compose._gridFor('auto', panels.length);
          const gap = 3;
          return {
            count: panels.length,
            cellW: (App.doc.canvas.width_mm - 10 - gap * (layout.cols - 1)) / layout.cols,
            cellH: (App.doc.canvas.height_mm - 10 - gap * (layout.rows - 1)) / layout.rows,
            titles: App.doc.elements.filter(el => el && el.type === 'chart')
              .map(el => el.chart.axes.title)
          };
        }""")
        self.assertEqual(grid["count"], 6)
        self.assertGreaterEqual(grid["cellW"], 59.9)
        self.assertGreaterEqual(grid["cellH"], 44.9)
        self.assertTrue(all(not title.startswith("Reference") for title in grid["titles"]))
        page.context.close()

    def test_32_gemini_single_block_does_not_group_by_elapsed_time(self):
        fixture = INSTRUMENT_FIXTURES / "micromeritics_text_gemini_cheminfo.txt"
        page = self.open_page(1280, 900)
        self._open_instrument(page, fixture)
        self._finish_instrument(page)
        chart = page.evaluate("""() => App.doc.elements.find(el =>
          el && el.type === 'chart' && el.chart.data.source_info &&
          el.chart.data.source_info.instrument.format_id === 'micromeritics_text')""")
        self.assertIsNotNone(chart)
        self.assertNotEqual(chart["chart"]["mapping"].get("group"), "Elapsed Time (h:min)")
        self.assertIsNone(chart["chart"]["mapping"].get("group"))
        page.context.close()

    def test_33_stare_multiblock_wizard_creates_charts(self):
        fixture = (ROOT / "docs" / "optimization" / "instruments" / "fixtures" /
                   "mettler_stare_text_pytga_tga_dsc.txt")
        if not fixture.is_file():
            self.skipTest("缺少 ignored STARe 样本")
        page = self.open_page(1280, 900)
        self._open_instrument(page, fixture)
        self.assertEqual(page.locator("[data-instrument-block]").count(), 2)
        self._finish_instrument(page)
        charts = page.evaluate("""() => App.doc.elements.filter(el =>
          el && el.type === 'chart' && el.chart.data.source_info &&
          el.chart.data.source_info.instrument.format_id === 'mettler_stare_text')""")
        self.assertEqual(len(charts), 2)
        self.assertTrue(all(chart["chart"]["mapping"].get("x") and
                            chart["chart"]["mapping"].get("y") for chart in charts))
        self.assertTrue(all(chart["chart"]["mapping"].get("group") != "Block"
                            for chart in charts))
        page.context.close()

    def test_34_dense_instrument_grids_expand_to_panel_minimums(self):
        fixtures = [
            (ROOT / "docs" / "optimization" / "instruments" / "fixtures" / "xps_eds" /
             "specs_sle_16086027_RRGV13_fresh.sle", 8),
            (INSTRUMENT_FIXTURES / "bruker_raw_5013537_cooling2.raw", 3),
            (ROOT / "docs" / "optimization" / "instruments" / "fixtures" /
             "ta_trios_text_chm343_indium.txt", 3),
        ]
        for fixture, expected in fixtures:
            with self.subTest(fixture=fixture.name):
                if not fixture.is_file():
                    self.skipTest("缺少仪器样本：" + fixture.name)
                page = self.open_page(1280, 900)
                self._open_instrument(page, fixture)
                self.assertEqual(page.locator("[data-instrument-block]").count(), expected)
                self._finish_instrument(page)
                layout = page.evaluate("""() => {
                  const panels = App.doc.elements.filter(el =>
                    el && el.type === 'panel' && el.parent_id);
                  const grid = Compose._gridFor('auto', panels.length);
                  const gap = 3;
                  return {
                    count: panels.length,
                    canvas: App.doc.canvas,
                    cellW: (App.doc.canvas.width_mm - 10 - gap * (grid.cols - 1)) / grid.cols,
                    cellH: (App.doc.canvas.height_mm - 10 - gap * (grid.rows - 1)) / grid.rows
                  };
                }""")
                self.assertEqual(layout["count"], expected)
                self.assertGreaterEqual(layout["cellW"], 59.9, fixture.name)
                self.assertGreaterEqual(layout["cellH"], 44.9, fixture.name)
                page.context.close()

    def test_35_xps_peak_fit_templates_match_vamas_regions(self):
        path = Path(r"E:\绘图框架\示例数据\仪器原始数据\01_XPS\XPS_VAMAS_C1s-N1s-O1s_未荷电校正.vms")
        if not path.is_file():
            self.skipTest("缺少 VAMAS C1s/N1s/O1s 样本")
        page = self.open_page(1280, 900)
        try:
            self._open_instrument(page, path)
            self._finish_instrument(page)
            shots = Path(tempfile.gettempdir()) / "fig_e2e"
            shots.mkdir(parents=True, exist_ok=True)
            for region, template_id in (
                    ("n1s", "xps-n1s-ndoped-carbon"),
                    ("o1s", "xps-o1s-oxide-carbon")):
                chart = page.evaluate("""region => App.doc.elements.find(el => {
                  if (!el || el.type !== 'chart' || !el.chart.data.source_info) return false;
                  const info = el.chart.data.source_info;
                  const label = String((info.block && info.block.label) || el.name || '')
                    .replace(/\\s+/g, '').toLowerCase();
                  return info.instrument && info.instrument.format_id === 'vamas' &&
                    label === region;
                })""", region)
                self.assertIsNotNone(chart, region + " chart not found")
                page.locator("#tab-layers").click()
                page.locator('.layer-row[data-id="%s"]' % chart["id"]).click()
                page.locator("#tab-props").click()
                page.get_by_role("button", name="分峰拟合", exact=True).click()
                page.wait_for_selector('[data-testid="peak-fit-dialog"]', timeout=10000)
                state = page.evaluate("""chartId => {
                  const el = document.querySelector('.peak-fit-dialog') ||
                    document.querySelector('[data-testid="peak-fit-dialog"]');
                  const select = el.querySelector('[data-testid="peak-fit-template"]');
                  const inputs = [...el.querySelectorAll('.peak-fit-field')]
                    .find(field => field.textContent.includes('能量窗口'))
                    .querySelectorAll('input');
                  const chart = App.doc.elements.find(item =>
                    item && item.id === chartId);
                  const data = chart.chart.data.inline, mapping = chart.chart.mapping;
                  const index = data.columns.indexOf(mapping.x);
                  const xs = data.rows.map(row => Number(row[index])).filter(Number.isFinite);
                  const yi = data.columns.indexOf(mapping.y);
                  const main = data.rows.reduce((best, row) =>
                    Number(row[yi]) > Number(best[yi]) ? row : best);
                  const centers = [...el.querySelectorAll('.peak-fit-component-row')]
                    .map(row => Number(row.children[2].querySelector('input').value));
                  const path = el.querySelector('.peak-fit-preview path.peak-fit-raw');
                  return {template: select.value,
                    source: el.querySelector('[data-testid="peak-fit-charge-source"]').value,
                    ownReferenceCount: el.querySelectorAll('[data-testid="peak-fit-charge"]').length,
                    warning: el.querySelector('[data-testid="peak-fit-charge-warning"]').textContent,
                    main: Number(main[index]), centers: centers,
                    correction: chart.chart.data.source_info.instrument.charge_correction || null,
                    window: [...inputs].map(input => Number(input.value)),
                    min: Math.min(...xs), max: Math.max(...xs),
                    preview: el.querySelector('.peak-fit-preview').textContent,
                    path: path && path.getAttribute('d')};
                }""", chart["id"])
                self.assertEqual(state["template"], template_id, region)
                self.assertEqual(state["ownReferenceCount"], 0, region)
                self.assertNotIn("窗口内没有数据点", state["preview"], region)
                self.assertTrue(state["path"], region + " preview has no data path")
                self.assertLessEqual(max(state["window"][0], state["min"]),
                                     min(state["window"][1], state["max"]), region)
                if region == "n1s":
                    self.assertIn("单篇报道",
                                  page.locator(".peak-fit-evidence-badge").all_inner_texts())
                    self.assertEqual(state["source"], "none")
                    self.assertEqual(state["warning"],
                        "该区域可能未做荷电校正：建议先在 C 1s 子图完成校正并勾选“同时应用到同一文件的其他区域”，或在此手动输入 Δ",
                        state)
                    page.locator('[data-testid="peak-fit-charge-source"]').select_option("manual")
                    page.locator('[data-testid="peak-fit-manual-delta"]').fill("-6.70")
                    page.locator('[data-testid="peak-fit-manual-delta"]').press("Tab")
                    manual = page.evaluate("""chartId => {
                      const dialog = document.querySelector('[data-testid="peak-fit-dialog"]');
                      const chart = App.doc.elements.find(item => item && item.id === chartId).chart;
                      const data = chart.data.inline, mapping = chart.mapping;
                      const xi = data.columns.indexOf(mapping.x), yi = data.columns.indexOf(mapping.y);
                      const row = data.rows.reduce((best, item) =>
                        Number(item[yi]) > Number(best[yi]) ? item : best);
                      const delta = Number(dialog.querySelector(
                        '[data-testid="peak-fit-charge-delta"]').textContent.split('=')[1]
                          .replace('eV', '').trim());
                      const peak = Number(row[xi]) + delta;
                      const ranges = [...dialog.querySelectorAll('.peak-fit-component-row')]
                        .map(item => [...item.children[3].querySelectorAll('input')]
                          .map(input => Number(input.value)));
                      const field = [...dialog.querySelectorAll('.peak-fit-field')]
                        .find(item => item.textContent.includes('能量窗口'));
                      return {rawPeak: Number(row[xi]), delta: delta, peak: peak,
                        inTemplate: ranges.some(range =>
                          peak >= range[0] && peak <= range[1]),
                        ranges: ranges,
                        window: [...field.querySelectorAll('input')].map(input =>
                          Number(input.value)),
                        warning: dialog.querySelector(
                          '[data-testid="peak-fit-charge-warning"]').textContent};
                    }""", chart["id"])
                    self.assertGreater(manual["rawPeak"], 405.4)
                    self.assertLess(manual["rawPeak"], 405.9)
                    self.assertAlmostEqual(manual["delta"], -6.70, places=2)
                    self.assertAlmostEqual(manual["peak"], manual["rawPeak"] - 6.7, places=2)
                    self.assertTrue(manual["inTemplate"], "manual Δ should align the main peak with a template range")
                    self.assertAlmostEqual(manual["window"][0], 394, delta=0.1)
                    self.assertAlmostEqual(manual["window"][1], 408, delta=0.1)
                    self.assertIn([400.9, 401.9], manual["ranges"])
                    self.assertIn([402, 405], manual["ranges"])
                    self.assertFalse(manual["warning"])
                    self.assertLessEqual(manual["window"][0], manual["peak"])
                    self.assertGreaterEqual(manual["window"][1], manual["peak"])
                    page.evaluate("""() => {
                      const toast = document.querySelector('#toast-root');
                      if (toast) toast.replaceChildren();
                      const panel = document.querySelector('.peak-fit-right');
                      if (panel) panel.scrollTop = 0;
                    }""")
                    page.screenshot(path=str(shots / "xps_n1s_fit_dialog.png"), full_page=True)
                    page.get_by_role("button", name="重新拟合", exact=True).click()
                    page.wait_for_function(
                        "() => document.querySelector('.peak-fit-stats').textContent.includes('R²')",
                        timeout=15000)
                    page.get_by_role("button", name="确认并写入图表", exact=True).click()
                    page.wait_for_selector('[data-testid="peak-fit-dialog"]',
                                           state="detached", timeout=10000)
                    stored = page.evaluate("""chartId => {
                      const chart = App.doc.elements.find(item => item && item.id === chartId).chart;
                      const fit = chart.fit || {};
                      const correction = chart.fit && chart.fit.spec.charge_correction;
                      return {shift: correction && correction.shift,
                        source: correction && correction.reference_component,
                        citations: (fit.components || []).map(item => item.sources || []),
                        evidence: (fit.components || []).map(item => item.evidence),
                        specSources: (fit.spec.components || []).map(item => item.sources || [])};
                    }""", chart["id"])
                    self.assertAlmostEqual(stored["shift"], -6.7, places=2)
                    self.assertEqual(stored["source"], "Manual Δ")
                    self.assertTrue(any(stored["citations"]))
                    self.assertIn("single_paper", stored["evidence"])
                    self.assertTrue(any(stored["specSources"]))
                    continue
                page.locator(".peak-fit-modal .ui-modal-close").click()
                page.wait_for_selector('[data-testid="peak-fit-dialog"]',
                                       state="detached", timeout=5000)
            page.evaluate("""() => {
              const charts = App.doc.elements.filter(el =>
                el && el.type === 'chart' && el.chart.data.source_info &&
                el.chart.data.source_info.instrument.format_id === 'vamas');
              const c1 = charts.find(el => String(el.name || '').replace(/\\s+/g, '')
                .toLowerCase() === 'c1s');
              const n1 = charts.find(el => String(el.name || '').replace(/\\s+/g, '')
                .toLowerCase() === 'n1s');
              const correction = {component_id: 'peak-2', reference_component: 'C-C / C-H',
                measured_position_eV: 291.5, target_eV: 284.8, shift: -6.7,
                apply_to_siblings: true};
              c1.chart.fit = {spec: {charge_correction: correction},
                result: {charge_correction: correction}};
              return n1.id;
            }""")
            n_chart = page.evaluate("""() => App.doc.elements.find(el =>
              el && el.type === 'chart' && /n\\s*1s/i.test(el.name || ''))""")
            page.locator("#tab-layers").click()
            page.locator('.layer-row[data-id="%s"]' % n_chart["id"]).click()
            page.locator("#tab-props").click()
            page.get_by_role("button", name="分峰拟合", exact=True).click()
            page.wait_for_selector('[data-testid="peak-fit-dialog"]', timeout=10000)
            inherited = page.evaluate("""() => {
              const dialog = document.querySelector('[data-testid="peak-fit-dialog"]');
              const field = [...dialog.querySelectorAll('.peak-fit-field')]
                .find(item => item.textContent.includes('能量窗口'));
              return {source: dialog.querySelector(
                  '[data-testid="peak-fit-charge-source"]').value,
                delta: dialog.querySelector(
                  '[data-testid="peak-fit-charge-delta"]').textContent,
                note: dialog.querySelector(
                  '[data-testid="peak-fit-charge-note"]').textContent,
                window: [...field.querySelectorAll('input')].map(input =>
                    Number(input.value))};
            }""")
            self.assertEqual(inherited["source"], "c1s")
            self.assertIn("-6.70", inherited["delta"])
            self.assertIn("沿用 C 1s 的荷电校正", inherited["note"])
            n_data_range = page.evaluate("""id => {
              const chart = App.doc.elements.find(el => el && el.id === id).chart;
              const x = chart.data.inline.rows.map(row =>
                Number(row[chart.data.inline.columns.indexOf(chart.mapping.x)]));
              return [Math.min(...x), Math.max(...x)];
            }""", n_chart["id"])
            self.assertLessEqual(max(inherited["window"][0], n_data_range[0]),
                                 min(inherited["window"][1], n_data_range[1]))
            page.locator(".peak-fit-modal .ui-modal-close").click()
            page.wait_for_selector('[data-testid="peak-fit-dialog"]',
                                   state="detached", timeout=5000)
            page.locator("#tab-layers").click()
            page.locator('.layer-row[data-id="%s"]' % n_chart["id"]).click()
            page.locator("#tab-props").click()
            page.get_by_role("button", name="分峰拟合", exact=True).click()
            page.wait_for_selector('[data-testid="peak-fit-dialog"]', timeout=10000)
            shifted = page.evaluate("""() => {
              const dialog = document.querySelector('[data-testid="peak-fit-dialog"]');
              const field = [...dialog.querySelectorAll('.peak-fit-field')]
                .find(item => item.textContent.includes('能量窗口'));
              return {source: dialog.querySelector(
                  '[data-testid="peak-fit-charge-source"]').value,
                note: dialog.querySelector('[data-testid="peak-fit-charge-note"]').textContent,
                window: [...field.querySelectorAll('input')].map(item => Number(item.value))};
            }""")
            self.assertEqual(shifted["source"], "c1s")
            self.assertIn("不会重复平移", shifted["note"])
            self.assertAlmostEqual(shifted["window"][0], 394, delta=0.1)
            page.locator(".peak-fit-modal .ui-modal-close").click()
            page.wait_for_selector('[data-testid="peak-fit-dialog"]',
                                   state="detached", timeout=5000)
        finally:
            page.context.close()

    def test_36_xps_peak_fit_sle_and_avantage_regions_open_with_data(self):
        fixtures = [
            (ROOT / "docs" / "optimization" / "instruments" / "fixtures" / "xps_eds" /
             "specs_sle_16086027_RRGV13_fresh.sle", "specs_sle", 8),
            (Path(r"E:\绘图框架\示例数据\仪器原始数据\01_XPS\XPS_ThermoAvantage_C1s-O1s-N1s-全谱.xlsx"),
             "thermo_avantage", 4),
        ]
        for path, format_id, expected_count in fixtures:
            with self.subTest(format_id=format_id):
                if not path.is_file():
                    self.skipTest("缺少 XPS 样本：" + path.name)
                page = self.open_page(1280, 900)
                try:
                    self._open_instrument(page, path)
                    self._finish_instrument(page)
                    charts = page.evaluate("""format => App.doc.elements.filter(el =>
                      el && el.type === 'chart' && el.chart.data.source_info &&
                      el.chart.data.source_info.instrument.format_id === format)""",
                      format_id)
                    self.assertEqual(len(charts), expected_count, path.name)
                    for chart in charts:
                        page.locator("#tab-layers").click()
                        page.locator('.layer-row[data-id="%s"]' % chart["id"]).click()
                        page.locator("#tab-props").click()
                        page.get_by_role("button", name="分峰拟合", exact=True).click()
                        page.wait_for_selector('[data-testid="peak-fit-dialog"]', timeout=10000)
                        state = page.evaluate("""chartId => {
                          const dialog = document.querySelector('[data-testid="peak-fit-dialog"]');
                          const chart = App.doc.elements.find(item => item && item.id === chartId);
                          const info = chart.chart.data.source_info;
                          const label = String((info.block && info.block.label) || chart.name || '');
                          const data = chart.chart.data.inline;
                          const xs = data.rows.map(row =>
                            Number(row[data.columns.indexOf(chart.chart.mapping.x)]));
                          const field = [...dialog.querySelectorAll('.peak-fit-field')]
                            .find(item => item.textContent.includes('能量窗口'));
                          const path = dialog.querySelector('.peak-fit-preview path.peak-fit-raw');
                          return {label: label, template: dialog.querySelector(
                            '[data-testid="peak-fit-template"]').value,
                            rows: dialog.querySelectorAll('.peak-fit-component-row').length,
                            path: path && path.getAttribute('d'),
                            preview: dialog.querySelector('.peak-fit-preview').textContent,
                            notes: dialog.querySelector('[data-testid="peak-fit-template-note"]').textContent,
                            window: [...field.querySelectorAll('input')].map(input =>
                              Number(input.value)),
                            min: Math.min(...xs), max: Math.max(...xs)};
                        }""", chart["id"])
                        normalized = state["label"].replace(" ", "").lower()
                        self.assertTrue(state["path"], state["label"])
                        self.assertNotIn("窗口内没有数据点", state["preview"], state["label"])
                        if normalized.startswith(("al2p", "survey")):
                            self.assertEqual(state["template"], "__manual__", state["label"])
                            self.assertEqual(state["rows"], 0, state["label"])
                            self.assertAlmostEqual(state["window"][0], state["min"],
                                                   delta=0.1, msg=state["label"])
                            self.assertAlmostEqual(state["window"][1], state["max"],
                                                   delta=0.1, msg=state["label"])
                        elif normalized.startswith("ti2p"):
                            self.assertEqual(state["template"], "xps-ti2p-supported",
                                             state["label"])
                        elif normalized.startswith("f1s"):
                            self.assertEqual(state["template"], "xps-f1s-doped",
                                             state["label"])
                        page.locator(".peak-fit-modal .ui-modal-close").click()
                        page.wait_for_selector('[data-testid="peak-fit-dialog"]',
                                               state="detached", timeout=5000)

                    if format_id == "specs_sle":
                        chart = charts[0]
                        page.evaluate("""id => {
                          const el = App.doc.elements.find(item => item && item.id === id);
                          el.name = 'Fe 2p';
                          const xs = Array.from({length: 401}, (_, index) =>
                            700 + 40 * index / 400);
                          el.chart.data = {
                            inline: {columns: ['Binding energy (eV)', 'Intensity (counts)'],
                              rows: xs.map(x => [x, 5 + 35 * Math.exp(
                                -4 * Math.LN2 * ((x - 710.7) / 1.2) ** 2)])},
                            source_info: {block: {label: 'Fe 2p'},
                              instrument: {technique: 'xps'}}
                          };
                          el.chart.mapping = {x: 'Binding energy (eV)',
                            y: 'Intensity (counts)'};
                          el.chart.axes = {xLabel: 'Binding energy (eV)',
                            yLabel: 'Intensity (counts)'};
                          el.chart.characterization = Object.assign(
                            {}, el.chart.characterization || {},
                            {technique: 'xps', x_reverse: true});
                        }""", chart["id"])
                        page.locator("#tab-layers").click()
                        page.locator('.layer-row[data-id="%s"]' % chart["id"]).click()
                        page.locator("#tab-props").click()
                        page.get_by_role("button", name="分峰拟合", exact=True).click()
                        page.wait_for_selector('[data-testid="peak-fit-dialog"]', timeout=10000)
                        self.assertEqual(page.locator(
                            '[data-testid="peak-fit-template"]').input_value(),
                            "xps-fe2p-guidance")
                        self.assertEqual(page.locator(".peak-fit-component-row").count(), 0)
                        self.assertGreater(
                            page.locator('[data-testid="peak-fit-guidance-table"] tr').count(), 0)
                        self.assertTrue(page.locator(
                            '[data-testid="peak-fit-template-note"]').inner_text())
                        shots = Path(tempfile.gettempdir()) / "fig_e2e"
                        shots.mkdir(parents=True, exist_ok=True)
                        page.locator(
                            '[data-testid="peak-fit-guidance-table"]').scroll_into_view_if_needed()
                        page.evaluate("""() => {
                          const toast = document.querySelector('#toast-root');
                          if (toast) toast.replaceChildren();
                        }""")
                        page.screenshot(
                            path=str(shots / "xps_fe2p_guidance_view.png"), full_page=True)
                        page.locator(".peak-fit-modal .ui-modal-close").click()
                        page.wait_for_selector('[data-testid="peak-fit-dialog"]',
                                               state="detached", timeout=5000)

                        page.evaluate("""id => {
                          const el = App.doc.elements.find(item => item && item.id === id);
                          const data = el.chart.data.inline;
                          const xi = data.columns.indexOf(el.chart.mapping.x);
                          el.name = 'N 1s';
                          el.chart.data.source_info.block.label = 'N 1s';
                          data.rows.forEach((row, index) => { row[xi] = 600 + index; });
                        }""", chart["id"])
                        page.locator("#tab-layers").click()
                        page.locator('.layer-row[data-id="%s"]' % chart["id"]).click()
                        page.locator("#tab-props").click()
                        page.get_by_role("button", name="分峰拟合", exact=True).click()
                        page.wait_for_selector('[data-testid="peak-fit-dialog"]', timeout=10000)
                        fallback = page.evaluate("""id => {
                          const dialog = document.querySelector('[data-testid="peak-fit-dialog"]');
                          const chart = App.doc.elements.find(item => item && item.id === id);
                          const data = chart.chart.data.inline;
                          const x = data.rows.map(row =>
                            Number(row[data.columns.indexOf(chart.chart.mapping.x)]));
                          const fields = [...dialog.querySelectorAll('.peak-fit-field')]
                            .find(field => field.textContent.includes('能量窗口'))
                            .querySelectorAll('input');
                          return {window: [...fields].map(input => Number(input.value)),
                            min: Math.min(...x), max: Math.max(...x),
                            notice: dialog.querySelector(
                              '[data-testid="peak-fit-window-notice"]').textContent};
                        }""", chart["id"])
                        self.assertAlmostEqual(fallback["window"][0], fallback["min"], delta=0.1)
                        self.assertAlmostEqual(fallback["window"][1], fallback["max"], delta=0.1)
                        self.assertIn("已改用数据全范围", fallback["notice"])
                        page.locator(".peak-fit-modal .ui-modal-close").click()
                        page.wait_for_selector('[data-testid="peak-fit-dialog"]',
                                               state="detached", timeout=5000)
                finally:
                    page.context.close()

    def test_37_xps_metal_template_picker_and_provenance(self):
        page = self.open_page(1280, 900)
        shots = Path(tempfile.gettempdir()) / "fig_e2e"
        shots.mkdir(parents=True, exist_ok=True)
        try:
            self.open_wizard(page)
            page.locator("[data-wizard-quick]").click()
            self.wait_overlays(page, 0, timeout=20000)
            chart_id = page.evaluate("""() => {
              const chart = App.doc.elements.find(el => el && el.type === 'chart');
              if (!chart) throw new Error('wizard did not create a chart');
              return chart.id;
            }""")

            def set_region(region, lo, hi, elements=None):
                page.evaluate("""args => {
                  const chart = App.doc.elements.find(el => el && el.id === args.id);
                  const points = 401;
                  const rows = Array.from({length: points}, (_, i) => {
                    const x = args.lo + (args.hi - args.lo) * i / (points - 1);
                    const peak = (center, width, height) =>
                      height * Math.exp(-4 * Math.LN2 * ((x - center) / width) ** 2);
                    const peaks = /C\\s*1s/i.test(args.region)
                      ? [[284.3, 0.8, 25], [285.0, 0.9, 70], [286.5, 1.0, 30],
                        [287.9, 1.1, 16], [289.3, 1.1, 12], [291.2, 1.8, 5],
                        [292.6, 1.2, 15], [295.4, 1.2, 7.5]]
                      : [[(args.lo + args.hi) / 2, 1.2, 40]];
                    return [x, 5 + 0.02 * (x - args.lo) + peaks.reduce(
                      (sum, item) => sum + peak(item[0], item[1], item[2]), 0)];
                  });
                  chart.name = args.region;
                  chart.chart.data = {
                    inline: {
                      columns: ['Binding energy (eV)', 'Intensity (counts)'],
                      rows: rows
                    },
                    source_info: Object.assign({
                      block: {label: args.region}, instrument: {technique: 'xps'}
                    }, args.elements ? {elements: args.elements} : {})
                  };
                  chart.chart.mapping = {x: 'Binding energy (eV)',
                    y: 'Intensity (counts)'};
                  chart.chart.axes = {xLabel: 'Binding energy (eV)',
                    yLabel: 'Intensity (counts)'};
                  chart.chart.characterization = Object.assign(
                    {}, chart.chart.characterization || {},
                    {technique: 'xps', x_reverse: true});
                }""", {"id": chart_id, "region": region, "lo": lo, "hi": hi,
                       "elements": elements})

            def mouse_click(locator):
                target = page.locator(locator)
                target.wait_for(state="visible", timeout=10000)
                target.scroll_into_view_if_needed()
                box = target.bounding_box()
                self.assertIsNotNone(box, locator)
                page.mouse.click(box["x"] + box["width"] / 2,
                                 box["y"] + box["height"] / 2)

            def open_fit(region, lo, hi, elements=None):
                set_region(region, lo, hi, elements)
                mouse_click("#tab-layers")
                mouse_click('.layer-row[data-id="%s"]' % chart_id)
                mouse_click("#tab-props")
                mouse_click('button:has-text("分峰拟合")')
                page.wait_for_selector('[data-testid="peak-fit-dialog"]', timeout=10000)
                return page.locator('[data-testid="peak-fit-template"]')

            template = open_fit("Pt 4f", 65, 82)
            self.assertEqual(template.input_value(), "xps-pt4f-supported")
            c1s_options = template.locator('optgroup[label="C 1s"] option')
            self.assertEqual(c1s_options.count(), 4)
            c1s_titles = c1s_options.all_text_contents()
            self.assertTrue(any("碳材料" in title for title in c1s_titles), c1s_titles)
            self.assertTrue(any("碳载金属" in title for title in c1s_titles), c1s_titles)
            self.assertTrue(any("氟化碳" in title for title in c1s_titles), c1s_titles)
            self.assertEqual(page.locator(".peak-fit-component-row").count(), 6)
            first_sources = page.locator(
                ".peak-fit-component-row:first-child .peak-fit-citation")
            self.assertEqual(set(first_sources.all_inner_texts()),
                             {"thermo_xps", "nist_srd20", "xpsfitting"})
            self.assertIn("Thermo Fisher", first_sources.first.get_attribute("title"))
            self.assertEqual(page.locator(
                ".peak-fit-component-row:first-child .peak-fit-evidence-badge").count(), 0)
            page.evaluate("""() => {
              const toast = document.querySelector('#toast-root');
              if (toast) toast.replaceChildren();
              const right = document.querySelector('.peak-fit-right');
              if (right) right.scrollTop = 0;
            }""")
            page.screenshot(path=str(shots / "xps_pt4f_fit_dialog.png"), full_page=True)
            mouse_click(".peak-fit-modal .ui-modal-close")
            page.wait_for_selector('[data-testid="peak-fit-dialog"]',
                                   state="detached", timeout=5000)

            template = open_fit("Pt4f", 65, 82)
            self.assertEqual(template.input_value(), "xps-pt4f-supported")
            mouse_click(".peak-fit-modal .ui-modal-close")
            page.wait_for_selector('[data-testid="peak-fit-dialog"]',
                                   state="detached", timeout=5000)

            template = open_fit("Ru3d", 276, 296)
            self.assertEqual(template.input_value(), "xps-ru3d-c1s")
            mouse_click(".peak-fit-modal .ui-modal-close")
            page.wait_for_selector('[data-testid="peak-fit-dialog"]',
                                   state="detached", timeout=5000)

            template = open_fit("C 1s", 280, 300, {
                "schema": "xps-elements/1", "confirmed": ["K", "Ca"],
                "categories": {"K": "metal", "Ca": "metal"}
            })
            state = page.evaluate("""id => {
              const chart = App.doc.elements.find(el => el && el.id === id).chart;
              return {region: chart.data.source_info.block.label,
                technique: chart.characterization.technique,
                elements: chart.data.source_info.elements};
            }""", chart_id)
            self.assertEqual(state["elements"]["categories"]["K"], "metal")
            self.assertEqual(template.input_value(), "xps-c1s-carbon-metal", state)
            self.assertIn("按人工确认的元素（K、Ca）推荐",
                          page.locator(".peak-fit-element-recommendation").inner_text())
            # C 1s 初始建议之后还有两次候选拟合。等比较完成再编辑规则。
            page.locator(".peak-fit-element-recommendation").filter(
                has_text="BIC=").wait_for(state="attached", timeout=90000)
            self.assertEqual(template.input_value(), "xps-c1s-carbon-metal")
            component_labels = page.locator(
                '.peak-fit-component-row input[aria-label="组分名称"]'
            ).evaluate_all("(inputs) => inputs.map(input => input.value)")
            self.assertTrue(any("K 2p" in label for label in component_labels),
                            component_labels)
            self.assertTrue(any(label == "碳酸盐 CO₃²⁻" for label in component_labels))
            self.assertFalse(any(label in ("金属碳化物 M–C", "O–C=O")
                                 for label in component_labels), component_labels)
            overlap = page.locator(
                '[data-testid="peak-fit-overlap-notice"]').inner_text()
            self.assertIn("K 2p3/2", overlap)
            self.assertIn("元素态参考 294.6 eV", overlap)
            self.assertIn("化合物中会有几 eV 化学位移", overlap)
            rules_text = page.locator('[data-testid="peak-fit-rules"]').inner_text()
            self.assertIn("K 2p₁/₂", rules_text)
            self.assertIn("元素规则", rules_text)
            self.assertIn("2.80 eV", rules_text)
            self.assertIn("0.50", rules_text)
            self.assertIn("1.50 eV ± 0.30 eV", rules_text)
            self.assertIn("确认含 K/Ca 加入", rules_text)
            self.assertIn("O–C=O 与其位置重叠，已合并", rules_text)
            co_index = next(i for i, label in enumerate(component_labels)
                            if label.startswith("C–O"))
            width_cell = page.locator('[data-testid="peak-fit-width-rule-%d"]' % co_index)
            original_width_rule = width_cell.input_value()
            width_cell.fill("fix")
            self.assertIn("半峰宽 = 固定",
                          page.locator('[data-testid="peak-fit-rules"]').inner_text())
            width_cell.fill(original_width_rule)
            carbonate_card = page.locator(
                '[data-testid="peak-fit-element-rule"][data-element="碳酸盐 CO₃²⁻"]')
            carbonate_toggle = carbonate_card.locator('input[type="checkbox"]')
            carbonate_toggle.uncheck()
            toggled_labels = page.locator(
                '.peak-fit-component-row input[aria-label="组分名称"]'
            ).evaluate_all("(inputs) => inputs.map(input => input.value)")
            self.assertIn("O–C=O", toggled_labels)
            self.assertNotIn("碳酸盐 CO₃²⁻", toggled_labels)
            carbonate_toggle.check()
            restored_labels = page.locator(
                '.peak-fit-component-row input[aria-label="组分名称"]'
            ).evaluate_all("(inputs) => inputs.map(input => input.value)")
            self.assertIn("碳酸盐 CO₃²⁻", restored_labels)
            self.assertNotIn("O–C=O", restored_labels)
            page.locator('[data-testid="peak-fit-auto"]').click()
            page.wait_for_function("""() => {
              const stats = document.querySelector('.peak-fit-stats');
              const status = document.querySelector('.peak-fit-status').textContent;
              return stats.textContent.includes('区域 SNR') && !status.includes('正在拟合');
            }""", timeout=90000)
            self.assertIn("区域 SNR", page.locator(".peak-fit-stats").inner_text(),
                          page.locator(".peak-fit-status").inner_text())
            self.assertIn("S/N", page.locator(".peak-fit-results thead").inner_text())
            self.assertTrue(page.locator(".peak-fit-results-wrap").count() >= 1)
            page.screenshot(path=str(shots / "peak_fit_rules_snr.png"), full_page=True)
            area_cell = page.locator('[data-testid="peak-fit-area-rule-%d"]' % co_index)
            area_cell.fill("Z*0.5")
            self.assertTrue(page.locator('[data-testid="peak-fit-auto"]').is_disabled())
            area_cell.fill("A*0.5#0.05")
            self.assertFalse(page.locator('[data-testid="peak-fit-auto"]').is_disabled())
            self.assertIn("± 0.05", page.locator('[data-testid="peak-fit-rules"]').inner_text())
            page.evaluate("""() => {
              const nativeFetch = window.fetch.bind(window);
              window.__peakFitSpec = null;
              window.fetch = (url, options) => {
                if (String(url).includes('/api/fit/peaks')) {
                  window.__peakFitSpec = JSON.parse(options.body).spec;
                }
                return nativeFetch(url, options);
              };
            }""")
            page.get_by_role("button", name="重新拟合", exact=True).click()
            page.wait_for_function("window.__peakFitSpec", timeout=30000)
            fit_spec = page.evaluate("window.__peakFitSpec")
            area_rule = next(item for item in fit_spec["constraints"]
                             if item["component"] == "peak-%d" % (co_index + 1)
                             and item["parameter"] == "area")
            self.assertEqual(area_rule["reference"], "peak-1")
            self.assertEqual(area_rule["value"], 0.5)
            self.assertEqual(area_rule["tolerance"], 0.05)
            main_index = next(i for i, label in enumerate(component_labels)
                              if "K 2p" in label and "3/2" in label)
            partner_index = next(i for i, label in enumerate(component_labels)
                                 if "K 2p" in label and "1/2" in label)
            main_marker = page.locator('[data-testid="peak-fit-center-%d"]' % main_index)
            partner_marker = page.locator('[data-testid="peak-fit-center-%d"]' % partner_index)
            before_gap = float(partner_marker.get_attribute("cx")) - float(main_marker.get_attribute("cx"))
            box = main_marker.bounding_box()
            page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
            page.mouse.down()
            page.mouse.move(box["x"] + box["width"] / 2 + 6,
                            box["y"] + box["height"] / 2, steps=2)
            page.mouse.up()
            after_gap = float(partner_marker.get_attribute("cx")) - float(main_marker.get_attribute("cx"))
            self.assertAlmostEqual(after_gap, before_gap, delta=1.5)
            page.screenshot(path=str(shots / "peak_fit_dependent_drag.png"), full_page=True)
            page.evaluate("""() => {
              FigAI.requestPeakProposal = options => {
                window.__peakProposalRequest = options;
                return Promise.resolve({background: 'shirley',
                  window: options.data_summary.window, components: [
                    {label: 'AI anchor', center: 284.8, center_bounds: [284, 285],
                      fwhm: 1, fwhm_bounds: [0.5, 1.5], shape: 'pseudo_voigt'},
                    {label: 'AI relation', center: 286, center_bounds: [285, 287],
                      fwhm: 1, fwhm_bounds: [0.5, 1.5], shape: 'pseudo_voigt',
                      constraints: [{type: 'relation', reference: 'A',
                        parameter: 'center', op: '+', value: 1.2}]}
                  ],
                  constraints: [], cautions: []});
              };
            }""")
            page.locator('[data-testid="peak-fit-ai"]').click()
            page.wait_for_function("window.__peakProposalRequest")
            ai_request = page.evaluate("window.__peakProposalRequest")
            self.assertTrue(ai_request["material_description"].startswith(
                "样品元素（人工确认）：K"))
            self.assertIn("AI 建议", page.locator('[data-testid="peak-fit-rules"]').inner_text())
            self.assertIn("1.20 eV", page.locator('[data-testid="peak-fit-rules"]').inner_text())
            mouse_click(".peak-fit-modal .ui-modal-close")
            page.wait_for_selector('[data-testid="peak-fit-dialog"]',
                                   state="detached", timeout=5000)
            template = open_fit("C1s", 280, 300, {
                "schema": "xps-elements/1", "confirmed": [], "categories": {}
            })
            template.select_option("xps-c1s-carbon-metal")
            no_element_labels = page.locator(
                '.peak-fit-component-row input[aria-label="组分名称"]'
            ).evaluate_all("(inputs) => inputs.map(input => input.value)")
            self.assertFalse(any(label in ("金属碳化物 M–C", "碳酸盐 CO₃²⁻") or
                                 "K 2p" in label for label in no_element_labels),
                             no_element_labels)
            mouse_click(".peak-fit-modal .ui-modal-close")
            page.wait_for_selector('[data-testid="peak-fit-dialog"]',
                                   state="detached", timeout=5000)
        finally:
            page.context.close()

    def test_38_specs_xps_element_review_records_confirmation_provenance(self):
        path = ROOT / "docs" / "optimization" / "instruments" / "fixtures" / "xps_eds" / \
            "specs_sle_16086027_RRGV13_fresh.sle"
        if not path.is_file():
            self.skipTest("缺少 SPECS SLE 样本")
        page = self.open_page(1280, 900)
        try:
            open_statuses = []
            page.on("response", lambda response: open_statuses.append(response.status)
                    if "/api/instrument/open" in response.url else None)
            self._open_instrument(page, path)
            self.assertTrue(open_statuses and open_statuses[-1] == 200, open_statuses)
            panel = page.locator('[data-xps-elements="1"]')
            self.assertTrue(panel.is_visible(), page.locator(
                '.dw-step[data-step="instrument"]').inner_text() +
                "\n" + page.locator("#toast-root").inner_text())
            self.assertIn("元素核验", panel.inner_text())
            shots = Path(tempfile.gettempdir()) / "fig_e2e"
            shots.mkdir(parents=True, exist_ok=True)
            panel.scroll_into_view_if_needed()
            page.screenshot(path=str(shots / "xps_element_review_specs.png"), full_page=True)

            ti = panel.locator('[data-xps-element="Ti"]')
            self.assertTrue(ti.is_checked())
            ti.uncheck()
            panel.locator('[data-xps-element-add-input]').fill("K")
            panel.locator('[data-xps-element-add]').click()
            self.assertIn("人工新增：K", panel.locator(
                '[data-xps-element-diff]').inner_text())
            self.assertIn("人工去除：Ti", panel.locator(
                '[data-xps-element-diff]').inner_text())

            self._finish_instrument(page)
            charts = page.evaluate("""() => App.doc.elements.filter(el =>
              el && el.type === 'chart' && el.chart.data.source_info &&
              el.chart.data.source_info.elements).map(el => el.chart.data.source_info.elements)""")
            self.assertTrue(charts)
            for elements in charts:
                self.assertEqual(elements["schema"], "xps-elements/1")
                self.assertIn("K", elements["confirmed"])
                self.assertEqual(elements["categories"]["K"], "metal")
                self.assertNotIn("Ti", elements["confirmed"])
                self.assertIn("K", elements["added"])
                self.assertIn("Ti", elements["removed"])
        finally:
            page.context.close()

    def test_39_peak_fit_batch_write_is_one_undoable_commit(self):
        self._check_peak_fit_batch(False)

    def test_40_peak_fit_global_batch_and_mc_are_saved_and_undoable(self):
        self._check_peak_fit_batch(True)

    def test_56_peak_fit_offset_exception_saved_in_metadata_and_methods(self):
        self._check_peak_fit_batch(True, offset_exception=True)

    def _check_peak_fit_batch(self, global_fit, offset_exception=False):
        page = self.open_page(1100, 800)
        try:
            self.open_wizard(page)
            page.locator("[data-wizard-quick]").click()
            self.wait_overlays(page, 0, timeout=20000)
            chart_id = page.evaluate("""async () => {
              const chart = App.doc.elements.find(el => el && el.type === 'chart');
              const rows = Array.from({length: 241}, (_, i) => {
                const x = 280 + 16 * i / 240;
                const peak = (center, width, height) =>
                  height * Math.exp(-4 * Math.LN2 * ((x - center) / width) ** 2);
                const noise = 3 * Math.sin(i * 1.73) + 2 * Math.cos(i * 0.71);
                return [x, 20 + noise + peak(284.8, 0.9, 80) + peak(286.3, 1.2, 35)];
              });
              chart.name = 'Sample 02';
              chart.chart.data = {inline: {
                columns: ['Binding energy (eV)', 'Intensity (counts)'], rows
              }, source_info: {block_label: 'C',
                instrument: {technique: 'xps'}}};
              chart.chart.mapping = {x: 'Binding energy (eV)',
                y: 'Intensity (counts)'};
              chart.chart.characterization = {technique: 'XPS', x_reverse: true};
              const sibling = JSON.parse(JSON.stringify(chart));
              sibling.id = chart.id + '-batch-target';
              sibling.name = 'Sample 03';
              App.doc.elements.push(sibling);
              const setup = await App.commit([{op: 'set_doc_title',
                title: 'Batch fit undo fixture'}], {label: 'Prepare batch fit fixture',
                source: 'user'});
              if (!setup || !setup.applied) throw new Error('fixture setup commit failed');
              return chart.id;
            }""")
            page.locator("#tab-layers").click()
            page.locator('.layer-row[data-id="%s"]' % chart_id).click()
            page.locator("#tab-props").click()
            page.locator('button:has-text("分峰拟合")').click()
            page.wait_for_selector('[data-testid="peak-fit-dialog"]', timeout=10000)
            page.locator('[data-testid="peak-fit-auto"]').click()
            page.wait_for_function("""() => document.querySelector('.peak-fit-stats')
              .textContent.includes('区域 SNR')""", timeout=30000)
            remove_low = page.locator('[data-testid="peak-fit-remove-low-snr"]')
            self.assertTrue(remove_low.is_visible())
            component_count = page.locator(".peak-fit-component-row").count()
            remove_low.click()
            page.wait_for_function("""() => document.querySelector('.peak-fit-status')
              .textContent.includes('已移除') &&
              document.querySelector('.peak-fit-stats').textContent.includes('区域 SNR')""",
                                   timeout=30000)
            self.assertLess(page.locator(".peak-fit-component-row").count(), component_count)
            if global_fit:
                page.locator('[data-testid="peak-fit-mc"]').click()
                page.wait_for_function("() => document.querySelector('.peak-fit-stats').textContent.includes('Monte Carlo 请求 50 份，完成 50 份')", timeout=35000)
                self.assertIn('其中 ', page.locator('.peak-fit-stats').inner_text())
                self.assertIn('份收敛', page.locator('.peak-fit-stats').inner_text())
                with page.expect_download() as download:
                    page.get_by_test_id('peak-fit-download-methods').click()
                methods = Path(download.value.path()).read_text(encoding='utf-8')
                self.assertIn('Monte Carlo 请求 50 份，完成 50 份，其中 ', methods)
                self.assertIn('converged; SD uses converged refits only', methods)
                self.assertIn("面积 ±", page.locator('.peak-fit-results').inner_text())
            batch = page.locator('[data-testid="peak-fit-batch"]')
            self.assertFalse(batch.is_disabled())
            batch.click()
            joint = page.locator('[data-testid="peak-fit-batch-global"]')
            self.assertFalse(joint.is_checked())
            offset_checks = page.locator('[data-testid^="peak-fit-offset-exception-"]')
            self.assertEqual(offset_checks.count(), page.locator('.peak-fit-component-row').count())
            for check in offset_checks.all():
                self.assertFalse(check.is_checked())
                self.assertTrue(check.is_disabled())
            if global_fit: joint.check()
            exception_id = None
            if offset_exception:
                check = offset_checks.nth(1)
                self.assertIn('峰位逐样品独立', check.locator('..').inner_text())
                check.check()
                exception_id = check.get_attribute('data-testid').removeprefix('peak-fit-offset-exception-')
            page.locator('[data-testid="peak-fit-batch-preview"]').click()
            page.wait_for_selector('[data-testid="peak-fit-batch-comparison"]',
                                   timeout=30000)
            comparison = page.locator('[data-testid="peak-fit-batch-comparison"]')
            self.assertEqual(comparison.locator("thead tr:first-child th[data-chart-id]").count(), 2)
            self.assertIn("Sample 02", comparison.inner_text())
            self.assertIn("Sample 03", comparison.inner_text())
            self.assertIn("区域 SNR", comparison.inner_text())
            self.assertIn("中心 eV", comparison.inner_text())
            component_rows = comparison.locator("tbody tr[data-component-id]")
            self.assertGreater(component_rows.count(), 0)
            for row in component_rows.all():
                self.assertEqual(row.locator("td").count(), 8)
            history_before = page.evaluate("App.doc.history.length")
            page.locator('[data-testid="peak-fit-batch-write"]').click()
            try:
                page.wait_for_selector('[data-testid="peak-fit-batch-comparison"]',
                                       state="detached", timeout=10000)
            except Exception:
                self.fail("batch write did not close: " +
                          page.locator(".peak-fit-batch-comparison .peak-fit-status").inner_text())
            fits = page.evaluate("""() => App.doc.elements.filter(el =>
              el && el.type === 'chart' && el.chart.fit).map(el => el.id)""")
            self.assertEqual(set(fits), {chart_id, chart_id + "-batch-target"})
            if global_fit:
                stored = page.evaluate("() => App.doc.elements.filter(e => e.chart && e.chart.fit).map(e => e.chart.fit)")
                for fit in stored:
                    self.assertEqual(fit["spec"]["fit_mode"], "global")
                    self.assertTrue(all(fit["spec"]["shared"].values()))
                    self.assertEqual(fit["result"]["uncertainty"]["completed"], 50)
                    self.assertTrue(all(c["area_pct_sd"] >= 0 for c in fit["components"]))
                    expected_exceptions = [exception_id] if offset_exception else []
                    self.assertEqual(fit['spec']['shared_result']['offset_exceptions'], expected_exceptions)
                    if offset_exception:
                        self.assertEqual(fit['spec']['shared']['offset_exceptions'], expected_exceptions)
                        self.assertIn(exception_id, fit['spec']['shared_result']['independent_offsets'])
                methods = page.evaluate("""() => PeakFitting.methodsText(App.doc.elements
                  .filter(e => e.chart && e.chart.fit).map(e => ({chartEl:e, region:'C 1s',
                    spec:e.chart.fit.spec, result:{...e.chart.fit.result, components:e.chart.fit.components}})))""")
                self.assertIn('峰位共享：', methods)
                self.assertIn('；逐样品独立：', methods)
                if offset_exception:
                    label = next(c['label'] for c in stored[0]['components'] if c['id'] == exception_id)
                    self.assertIn('逐样品独立：' + label, methods)
            self.assertEqual(page.evaluate("App.doc.history.length"), history_before + 1)
            page.locator(".peak-fit-modal .ui-modal-close").click()
            page.wait_for_selector('[data-testid="peak-fit-dialog"]',
                                   state="detached", timeout=5000)
            undo = page.locator("#btn-undo")
            self.assertFalse(undo.is_disabled())
            undo.click()
            try:
                page.wait_for_function("""ids => ids.every(id => {
                  const chart = App.doc.elements.find(el => el && el.id === id);
                  return chart && !chart.chart.fit;
                })""", arg=[chart_id, chart_id + "-batch-target"], timeout=10000)
            except Exception as exc:
                state = page.evaluate("""ids => ({
                  history: App.doc.history.map(item => ({
                    rev: item.rev, base_rev: item.base_rev, label: item.label,
                    kind: item.kind
                  })),
                  playhead: App.doc.meta && App.doc.meta.history_playhead,
                  fits: ids.map(id => {
                    const chart = App.doc.elements.find(el => el && el.id === id);
                    return {id, fit: !!(chart && chart.chart.fit)};
                  }),
                  undoDisabled: document.querySelector('#btn-undo').disabled,
                  toast: document.querySelector('#toast-root').innerText
                })""", [chart_id, chart_id + "-batch-target"])
                self.fail("one batch undo did not restore both charts: %r; %s" %
                          (exc, state))
        finally:
            page.context.close()

    def test_41_la_shape_calibration_locks_parameters(self):
        page = self.open_page(1280, 900)
        try:
            self.open_wizard(page)
            page.locator('[data-wizard-quick]').click()
            self.wait_overlays(page, 0, timeout=20000)
            chart_id = page.evaluate("""() => {
              const el = App.doc.elements.find(e => e.type === 'chart');
              el.name = 'C 1s';
              el.chart.data = {inline: {columns:['x','y'], rows: Array.from({length:241}, (_,i) => {
                const x = 280 + 16*i/240;
                return [x, 2 + 100*Math.exp(-4*Math.LN2*((x-284.5)/0.9)**2) +
                  20*Math.exp(-4*Math.LN2*((x-286.4)/1.1)**2)];
              })},source_info:{block_label:'C1s', instrument:{technique:'xps',model:'test instrument'},
                 acquisition:{pass_energy:{value:20,unit:'eV'}}}};
              el.chart.mapping={x:'x',y:'y'};
              el.chart.characterization={technique:'XPS',x_reverse:true};
              return el.id;
            }""")
            page.evaluate("id => PeakFitting.open(id)", chart_id)
            page.wait_for_selector('[data-testid="peak-fit-dialog"]')
            page.locator('[data-testid="peak-fit-template"]').select_option('xps-c1s-carbon')
            self.assertIn('默认初值，未经标样标定',page.locator('.peak-fit-components').inner_text())
            self.assertEqual(page.locator('.peak-fit-component-row select').first.input_value(),'la')
            page.locator('[data-testid="peak-fit-auto"]').click()
            page.wait_for_function("() => document.querySelector('.peak-fit-stats').textContent.includes('区域 SNR')")
            page.get_by_role('button',name='保存为峰形标定',exact=True).click()
            page.locator('[data-testid="peak-fit-calibration-component"]').select_option('peak-1')
            page.locator('.ui-modal-overlay').last.get_by_role('button',name='保存',exact=True).click()
            use=page.locator('[data-testid="peak-fit-calibration-peak-1"]')
            use.wait_for()
            use.check()
            self.assertIn('已标定',page.locator('.peak-fit-components').inner_text())
            requests=[]
            page.on('request',lambda r: requests.append(json.loads(r.post_data)) if r.url.endswith('/api/fit/peaks') else None)
            page.get_by_role('button',name='重新拟合',exact=True).click()
            page.wait_for_function("() => document.querySelector('.peak-fit-stats').textContent.includes('区域 SNR') && !document.querySelector('.peak-fit-status').textContent.includes('正在拟合')")
            self.assertTrue(requests)
            locked=requests[-1]['spec']['components'][0]
            for key in ('fwhm','alpha','beta','gauss_fwhm'):
                self.assertTrue(locked[key]['fixed'],key)
            page.get_by_role('button',name='确认并写入图表',exact=True).click()
            page.wait_for_selector('[data-testid="peak-fit-dialog"]',state='detached')
            fit=page.evaluate("id => App.doc.elements.find(e => e.id === id).chart.fit",chart_id)
            self.assertTrue(fit['components'][0]['calibration'])
            for key in ('fwhm','alpha','beta','gauss_fwhm'):
                self.assertEqual(fit['components'][0][key],locked[key]['value'])
            page.evaluate("id => { PeakFitting.open(id); }",chart_id)
            page.wait_for_selector('[data-testid="peak-fit-calibration-peak-1"]')
            self.assertTrue(page.locator('[data-testid="peak-fit-calibration-peak-1"]').is_checked())
            page.get_by_role('button',name='重新拟合',exact=True).click()
            page.wait_for_function("() => document.querySelector('.peak-fit-stats').textContent.includes('区域 SNR') && !document.querySelector('.peak-fit-status').textContent.includes('正在拟合')")
            for key in ('fwhm','alpha','beta','gauss_fwhm'):
                self.assertTrue(requests[-1]['spec']['components'][0][key]['fixed'])
        finally:
            page.context.close()

    def _open_xps_carbon(self, page):
        self.open_wizard(page)
        page.locator('[data-wizard-quick]').click()
        self.wait_overlays(page, 0, timeout=20000)
        chart_id = page.evaluate("""() => {
          const e=App.doc.elements.find(e=>e.type==='chart');
          e.name='C 1s';e.chart.mapping={x:'BE',y:'Counts'};
          e.chart.characterization={technique:'xps',x_reverse:true};
          e.chart.data={source_info:{block_label:'C 1s',elements:{confirmed:['C','O','Ca','K'],
            categories:{Ca:'metal',K:'metal'}}},inline:{columns:['BE','Counts'],
            rows:Array.from({length:401},(_,i)=>{const x=280+i*.05;
              return [x,5+[[284.8,150],[286.25,40],[287.95,30],[289.3,40],[292.8,35],[295.6,17.5]]
                .reduce((y,[c,h])=>y+h*Math.exp(-4*Math.LN2*((x-c)/1.2)**2),0)];})}};
          return e.id;
        }""")
        page.evaluate('id=>{PeakFitting.open(id);}',chart_id)

    def test_pending_xps_recommendation_preserves_manual_edit(self):
        page = self.open_page(1280, 900)
        paused = []
        try:
            # Hold the first candidate until the user has changed a field.
            page.route("**/api/fit/peaks", lambda route: paused.append(route), times=1)
            with page.expect_request("**/api/fit/peaks"):
                self._open_xps_carbon(page)
            label = page.locator('.peak-fit-component-row input[aria-label="组分名称"]').first
            label.fill("Manual C 1s")
            self.assertEqual(len(paused), 1)
            paused[0].continue_()
            page.locator(".peak-fit-element-recommendation").filter(
                has_text="BIC=").wait_for(state="attached", timeout=90000)
            self.assertEqual(label.input_value(), "Manual C 1s")
            self.assertIn("已保留当前编辑", page.locator(".peak-fit-element-recommendation").inner_text())
            self.assertEqual(page.get_by_test_id("peak-fit-template").input_value(),
                             "xps-c1s-carbon-metal")
        finally:
            page.context.close()

    def test_55_merged_carbon_template_rules_fixed_center_and_elements(self):
        page = self.open_page(1280, 900)
        try:
            self._open_xps_carbon(page)
            picker=page.get_by_test_id('peak-fit-template')
            self.assertEqual(picker.input_value(),'xps-c1s-carbon-metal')
            picker.select_option('xps-c1s-merged-284p8')
            self.assertTrue(page.get_by_test_id('peak-fit-fixed-center-0').is_checked())
            self.assertEqual(page.get_by_test_id('peak-fit-position-0').input_value(),'fix')
            labels=page.locator('.peak-fit-component-row input[aria-label="组分名称"]').evaluate_all('els=>els.map(e=>e.value)')
            self.assertEqual(labels[0],'C–C/C=C（合并主峰）')
            self.assertIn('CO₃²⁻/O–C=O',labels)
            self.assertNotIn('O–C=O',labels)
            self.assertFalse(any('sp²' in l or 'sp³' in l or 'π–π*' in l for l in labels))
            rules=page.get_by_test_id('peak-fit-rules')
            literature=rules.locator('.peak-fit-rule-card').filter(has=page.locator('.peak-fit-rule-origin',has_text='文献值'))
            self.assertEqual(literature.count(),4)
            for card in literature.all():self.assertTrue(card.locator('input[type=checkbox]').is_checked())
            self.assertEqual(page.get_by_test_id('peak-fit-width-rule-1').input_value(),'A*1')
            self.assertEqual(page.get_by_test_id('peak-fit-width-rule-2').input_value(),'A*1')
            self.assertIn('O–C=O 与其位置重叠，已合并',rules.inner_text())
            carbonate=page.locator('[data-testid="peak-fit-element-rule"][data-element="CO₃²⁻/O–C=O"] input')
            carbonate.uncheck()
            self.assertEqual(page.get_by_test_id('peak-fit-position-3').input_value(),'A+4.05#0.25')
            self.assertEqual(page.get_by_test_id('peak-fit-width-rule-3').input_value(),'')
            carbonate.check()
            # 候选比较与用户拟合共用 /api/fit/peaks，须等两次候选请求结束再监听。
            page.locator(".peak-fit-element-recommendation").filter(
                has_text="BIC=").wait_for(state="attached", timeout=90000)
            self.assertEqual(picker.input_value(), 'xps-c1s-merged-284p8')
            with page.expect_request('**/api/fit/peaks') as request:
                page.get_by_test_id('peak-fit-auto').click()
            spec=request.value.post_data_json['spec']
            self.assertEqual(spec['components'][0]['center'],dict(value=284.8,bounds=[284.8,284.8],fixed=True))
            page.wait_for_function("() => document.querySelector('.peak-fit-stats').textContent.includes('区域 SNR') && !document.querySelector('.peak-fit-status').textContent.includes('正在拟合')",timeout=90000)
        finally:
            page.context.close()

    def test_54_carbon_rule_provenance_conflicts_and_mc_methods(self):
        page = self.open_page(1280, 900)
        try:
            self.open_wizard(page)
            page.locator('[data-wizard-quick]').click()
            self.wait_overlays(page, 0, timeout=20000)
            chart_id = page.evaluate("""() => {
              const el = App.doc.elements.find(e => e.type === 'chart');
              el.name = 'C 1s';
              el.chart.mapping = {x:'BE', y:'Counts'};
              el.chart.characterization = {technique:'xps', x_reverse:true};
              el.chart.data = {source_info:{block_label:'C 1s'}, inline:{
                columns:['BE','Counts'], rows:Array.from({length:401}, (_,i) => {
                  const x=280+i*.05;
                  const peaks=[[284.4,.8,30],[285,1,100],[286.4,1.1,50],
                    [287.8,1.1,40],[288.9,1.1,40],[291,1.8,20]];
                  return [x,5+peaks.reduce((y,[c,w,h]) =>
                    y+h*Math.exp(-4*Math.LN2*((x-c)/w)**2),0)];
                })}};
              return el.id;
            }""")
            page.evaluate('id => { PeakFitting.open(id); }', chart_id)
            page.get_by_test_id('peak-fit-template').select_option('xps-c1s-carbon-metal')
            rules = page.get_by_test_id('peak-fit-rules')
            empirical = rules.locator('.peak-fit-rule-card').filter(
                has=page.locator('.peak-fit-rule-origin', has_text='经验值'))
            self.assertEqual(empirical.count(), 4, rules.inner_text())
            for card in empirical.all():
                self.assertFalse(card.locator('input[type="checkbox"]').is_checked())
                self.assertIn('经验值：', card.inner_text())
            mixed = empirical.filter(has_text='范围中点')
            self.assertIn('286.4 − C–C 284.8', mixed.inner_text())
            self.assertIn('286–286.8 eV', mixed.inner_text())
            self.assertIn('284.8–285.4 eV', mixed.inner_text())
            literature = rules.locator('.peak-fit-rule-card').filter(
                has=page.locator('.peak-fit-rule-origin', has_text='文献值'))
            self.assertEqual(literature.count(), 2)
            for card in literature.all():
                self.assertTrue(card.locator('input[type="checkbox"]').is_checked())
            carbonyl = literature.filter(has_text='287.4–288.1 eV')
            self.assertIn('287.4–288.1 eV（Moulder/NIST）', carbonyl.inner_text())
            self.assertIn('284.8–285.4 eV', carbonyl.inner_text())
            self.assertIn('grey2024_carbon_shifts', carbonyl.inner_text())
            self.assertEqual(page.locator('.peak-fit-relation-conflict').count(), 0)

            inject_conflict = [True]
            def fitted_response(route):
                response = route.fetch()
                payload = response.json()
                result = payload['result']
                carbonyl = next(c for c in result['components'] if c['label'] == 'C=O')
                reference = next(c for c in result['components'] if c['label'].startswith('C–C'))
                if inject_conflict[0]:
                    result['relation_conflicts'] = [{
                        'component':carbonyl['id'], 'reference':reference['id'],
                        'parameter':'center', 'expected':288.4, 'actual':288.1,
                        'bounds':[287.4,288.1]}]
                else:
                    result.pop('relation_conflicts', None)
                result['uncertainty'] = dict(requested=50, completed=12, converged=10,
                    timed_out=True, time_limit_seconds=30, seed=7)
                route.fulfill(response=response, json=payload)
            page.route('**/api/fit/peaks', fitted_response)
            page.get_by_role('button', name='重新拟合', exact=True).click()
            conflict = page.locator('.peak-fit-relation-conflict')
            conflict.wait_for()
            self.assertIn('规则与范围冲突：C=O 中心按规则应为 288.40 eV', conflict.inner_text())
            self.assertIn('已限制在范围 287.4–288.1 eV 内（以有出处的范围为准）', conflict.inner_text())
            with page.expect_download() as download:
                page.get_by_role('button', name='导出结果表', exact=True).click()
            import csv, io
            rows = list(csv.DictReader(io.StringIO(Path(download.value.path()).read_text(encoding='utf-8-sig'))))
            self.assertIn('conflicts', rows[0])
            self.assertEqual(sum(bool(row['conflicts']) for row in rows), 1)
            self.assertTrue(any(row['conflicts'] == conflict.inner_text() for row in rows))
            self.assertIn('Monte Carlo 请求 50 份，完成 12 份，其中 10 份收敛',
                          page.locator('.peak-fit-stats').inner_text())
            with page.expect_download() as download:
                page.get_by_test_id('peak-fit-download-methods').click()
            methods = Path(download.value.path()).read_text(encoding='utf-8')
            self.assertIn('Monte Carlo 请求 50 份，完成 12 份，其中 10 份收敛', methods)
            self.assertIn('Monte Carlo requested 50, completed 12, of which 10 converged', methods)
            self.assertIn('已超时 / timed out', methods)
            self.assertNotIn('50 份中', methods)
            self.assertNotIn('10 of 50 converged', methods)
            page.get_by_role('button', name='确认并写入图表', exact=True).click()
            page.wait_for_selector('[data-testid="peak-fit-dialog"]', state='detached')
            page.evaluate('id => { PeakFitting.open(id); }', chart_id)
            conflict.wait_for()
            inject_conflict[0] = False
            page.get_by_role('button', name='重新拟合', exact=True).click()
            conflict.wait_for(state='detached')
            self.assertEqual(conflict.count(), 0, 'missing relation_conflicts must clear previous warnings')
        finally:
            page.context.close()

    def test_42_xps_csv_bom_all_rows_and_bilingual_methods(self):
        path = INSTRUMENT_FIXTURES / 'vamas_4899130_3rd.vms'
        if not path.is_file(): self.skipTest('缺少公开多区域 VAMAS 样例')
        page = self.open_page(1280, 900)
        try:
            self._open_instrument(page,path)
            self._finish_instrument(page)
            chart_id=page.evaluate(r"() => App.doc.elements.find(e => e.type === 'chart' && /C\s*1s/i.test(e.name)).id")
            page.evaluate("id => { PeakFitting.open(id); }",chart_id)
            # This regression covers LA method parameters; the smart default may now choose symmetric peaks.
            page.locator('[data-testid="peak-fit-template"]').select_option('xps-c1s-carbon')
            page.locator('[data-testid="peak-fit-auto"]').click()
            page.wait_for_function("() => document.querySelector('.peak-fit-stats').textContent.includes('区域 SNR')",timeout=30000)
            count=page.locator('.peak-fit-results tbody tr').count()
            with page.expect_download() as download:
                page.get_by_role('button',name='导出结果表',exact=True).click()
            raw=Path(download.value.path()).read_bytes()
            self.assertTrue(raw.startswith(b'\xef\xbb\xbf'))
            import csv,io
            rows=list(csv.reader(io.StringIO(raw.decode('utf-8-sig'))))
            self.assertEqual(rows[0],['sample/chart','region','component','shape','center','center_err',
                'fwhm','fwhm_err','area','area_pct','area_pct_sd','snr','constraints','charge_shift',
                'background','r2','reduced_chi2','converged','fit_mode','calibration','conflicts',
                'source_sha256','offset_exceptions','charge_reference','charge_target_eV','charge_reference_region',
                'source_file','import_batch_id','chart_id'])
            self.assertEqual(len(rows),count+1)
            self.assertTrue(all(len(row)==29 for row in rows))
            with page.expect_download() as download:
                page.locator('[data-testid="peak-fit-download-methods"]').click()
            text=Path(download.value.path()).read_text(encoding='utf-8')
            delta=float(rows[1][13])
            self.assertIn('Δ=%.4f'%delta,text)
            self.assertIn('shirley',text)
            self.assertIn('中文方法',text)
            self.assertIn('English methods',text)
            self.assertIn('alpha=',text)
            page.context.grant_permissions(['clipboard-read','clipboard-write'])
            page.locator('[data-testid="peak-fit-copy-methods"]').click()
            page.wait_for_function("() => document.querySelector('.peak-fit-status').textContent.includes('已复制')")
            self.assertEqual(page.evaluate('navigator.clipboard.readText()').replace('\r\n','\n'),text)
            page.get_by_role('button',name='确认并写入图表',exact=True).click()
            page.wait_for_selector('[data-testid="peak-fit-dialog"]',state='detached')
            page.evaluate("id => { PeakFitting.open(id); }",chart_id)
            with page.expect_download() as download:
                page.get_by_role('button',name='导出结果表',exact=True).click()
            self.assertEqual(Path(download.value.path()).read_bytes(),raw)
            with page.expect_download() as download:
                page.locator('[data-testid="peak-fit-download-methods"]').click()
            self.assertEqual(Path(download.value.path()).read_text(encoding='utf-8'),text)
        finally:
            page.context.close()

    def test_43_xps_multiregion_report_is_one_transaction_and_undo(self):
        path = INSTRUMENT_FIXTURES / 'vamas_4899130_3rd.vms'
        if not path.is_file(): self.skipTest('缺少公开多区域 VAMAS 样例')
        page=self.open_page(1280,900)
        try:
            self._open_instrument(page,path)
            self._finish_instrument(page)
            page.evaluate("""async () => {
              const chart=App.doc.elements.find(e => e.type === 'chart');
              const unknown=JSON.parse(JSON.stringify(chart));
              unknown.id=chart.id+'-untemplated'; unknown.name='Ar2p';
              unknown.chart.data.source_info.block_label='Ar2p';
              App.doc.elements.push(unknown);
              const low=JSON.parse(JSON.stringify(chart));
              low.id=chart.id+'-low-signal'; low.name='N1s low signal';
              low.chart.data.source_info.block_label='N1s';
              const data=low.chart.data.inline;
              const yi=data.columns.indexOf(low.chart.mapping.y);
              const xi=data.columns.indexOf(low.chart.mapping.x);
              data.rows.forEach((row,i) => { row[xi]=394+14*i/(data.rows.length-1); row[yi]=5; });
              App.doc.elements.push(low);
              await App.commit([{op:'set_doc_title',title:'Report fixture with untemplated region'}],
                {label:'Prepare report fixture',source:'user'});
            }""")
            charts=page.evaluate("() => App.doc.elements.filter(e => e.type === 'chart')")
            chart_id=next(e['id'] for e in charts if 'C1s' in e['name'].replace(' ',''))
            page.locator('#tab-layers').click()
            page.locator('.layer-row[data-id="%s"]'%chart_id).click()
            page.locator('#tab-props').click()
            history_before=page.evaluate('App.doc.history.length')
            def with_conflict(route):
                response = route.fetch()
                payload = response.json()
                result = payload.get('result')
                if result and result.get('components'):
                    result['relation_conflicts'] = [{
                        'component': result['components'][0]['id'], 'reference': 'reference',
                        'parameter': 'center', 'expected': 288.4, 'actual': 288.1,
                        'bounds': [287.4, 288.1]}]
                route.fulfill(response=response, json=payload)
            page.route('**/api/fit/peaks', with_conflict)
            report=page.get_by_role('button',name='一键 XPS 报告',exact=True)
            report.click()
            summary=page.locator('[data-testid="xps-report-summary"]')
            page.wait_for_function("() => { const e=document.querySelector('[data-testid=\"xps-report-summary\"]'); return e && (e.dataset.complete || e.dataset.error); }",timeout=90000)
            self.assertEqual(summary.get_attribute('data-complete'),'true',summary.inner_text())
            fitted=page.evaluate("() => App.doc.elements.filter(e => e.chart && e.chart.fit)")
            self.assertTrue(fitted,summary.inner_text())
            for chart in fitted:
                component = chart['chart']['fit']['components'][0]
                expected = ('规则与范围冲突：' + component['label'] +
                    ' 中心按规则应为 288.40 eV，已限制在范围 287.4–288.1 eV 内（以有出处的范围为准）；实际 288.10 eV')
                table = summary.locator('table').filter(has=page.get_by_role('cell', name=component['label'], exact=True))
                self.assertTrue(any(expected in text for text in table.locator('tbody tr td:last-child').all_inner_texts()))
            self.assertEqual(page.evaluate('App.doc.history.length'),history_before+1)
            self.assertIn('元素（自动）',summary.inner_text())
            self.assertIn('元素（确认）',summary.inner_text())
            self.assertIn('Δ=',summary.inner_text())
            unfit=summary.locator('[data-testid="xps-report-unfitted"]').all_inner_texts()
            self.assertTrue(any('Ar2p：未拟合' in value and '模板' in value for value in unfit))
            self.assertTrue(any('N1s：未拟合' in value and '信号不足' in value for value in unfit))
            # Check every narrow spectrum with an automatic template: it must be fitted or have an explicit signal reason.
            refs=json.loads((ROOT/'presets'/'peak_references.json').read_text(encoding='utf-8'))
            templates=[t for t in refs['templates'] if t['technique']=='xps' and not t.get('guidance_only')]
            for chart in charts:
                if chart['id'].endswith('-low-signal'): continue
                region=chart['chart']['data']['source_info'].get('block_label') or chart['name']
                region_key=region.replace(' ','').lower()
                if any(t['region'].replace(' ','').lower()==region_key for t in templates):
                    self.assertTrue(any(e['id']==chart['id'] for e in fitted),region+' should have a fitted result: '+summary.inner_text())
            narrow_untemplated=[c for c in charts if not any(t['region'].replace(' ','').lower()==
                (c['chart']['data']['source_info'].get('block_label') or c['name']).replace(' ','').lower() for t in templates)
                and not any(w in c['name'].lower() for w in ('wide','survey'))]
            if narrow_untemplated: self.assertTrue(unfit)
            deltas={e['chart']['fit']['spec']['charge_correction']['shift'] for e in fitted}
            self.assertEqual(len(deltas),1)
            unfitted_correction=page.evaluate("() => App.doc.elements.find(e => e.name==='Ar2p').chart.data.source_info.instrument.charge_correction.shift")
            self.assertEqual(unfitted_correction,next(iter(deltas)))
            with page.expect_download() as download: summary.locator('[data-testid="xps-report-csv"]').click()
            import csv,io
            raw=Path(download.value.path()).read_bytes()
            self.assertTrue(raw.startswith(b'\xef\xbb\xbf'))
            rows=list(csv.reader(io.StringIO(raw.decode('utf-8-sig'))))
            self.assertEqual(len(rows)-1,sum(len(c['chart']['fit']['components']) for c in fitted))
            conflicts_index = rows[0].index('conflicts')
            conflicts = [row[conflicts_index] for row in rows[1:] if row[conflicts_index]]
            self.assertEqual(len(conflicts), len(fitted))
            self.assertTrue(all('规则与范围冲突：' in text and '288.40 eV' in text for text in conflicts))
            with page.expect_download() as download: summary.locator('[data-testid="xps-report-methods"]').click()
            text=Path(download.value.path()).read_text(encoding='utf-8')
            self.assertIn('Δ=%.4f'%next(iter(deltas)),text)
            self.assertIn('shirley',text)
            page.locator('.ui-modal-overlay').last.get_by_role('button',name='关闭',exact=True).click()
            page.locator('#btn-undo').click()
            page.wait_for_function("() => App.doc.elements.filter(e => e.chart && e.chart.fit).length===0")
            restored=page.evaluate("() => App.doc.elements.filter(e => e.type === 'chart')")
            self.assertEqual(restored,charts)
        finally:
            page.context.close()

    def test_52_k_ca_aliases_and_report_use_doublet_templates(self):
        page = self.open_page(1280, 900)
        try:
            self._open_instrument(page, INSTRUMENT_FIXTURES / 'vamas_4899130_3rd.vms')
            self._finish_instrument(page)
            ids = page.evaluate("""async () => {
              const source=App.doc.elements.find(e=>e.chart);
              const pv=(x,c,w,h)=>h*(.6*Math.exp(-4*Math.LN2*((x-c)/w)**2)+.4/(1+4*((x-c)/w)**2));
              const defs=[['C1s',280,300,284.8,0],['K',288,298,292.7,2.8],['Ca',342,356,347.2,3.5]];
              const charts=defs.map(([region,lo,hi,c,gap],i)=>{
                const e=JSON.parse(JSON.stringify(source));e.id='doublet-test-'+i;e.name=region;
                delete e.chart.fit;
                e.chart.mapping={x:'BE',y:'Counts'};
                e.chart.data.inline={columns:['BE','Counts'],rows:Array.from({length:401},(_,j)=>{
                  const x=lo+(hi-lo)*j/400;
                  return [x,3+pv(x,c,1.2,100)+(gap?pv(x,c+gap,1.2,50):0)+(i===1?pv(x,289.5,1.6,30):0)];
                })};
                e.chart.data.source_info.block_label=region;
                e.chart.data.source_info.elements={confirmed:['C','K','Ca'],detected:['C','K','Ca']};
                return e;
              });
              App.doc.elements=charts;
              await App.commit([{op:'set_doc_title',title:'Synthetic K/Ca template fixture'}],{source:'user'});
              return charts.map(e=>e.id);
            }""")
            # A deterministic API response covers the zero-height satellite's three UI renderers.
            def zero_satellite(route):
                response = route.fetch()
                payload = response.json()
                satellite = next((c for c in payload['result']['components'] if c['label'] == 'π–π* 卫星峰'), None)
                if satellite is not None:
                    satellite.update(height=0, area=0, area_percent=0, bounds_hit=['height'])
                route.fulfill(response=response, json=payload)
            page.route('**/api/fit/peaks', zero_satellite)
            for chart_id, aliases, template_id in (
                    (ids[1], ('K 2p', 'K2p', 'K'), 'xps-k2p'),
                    (ids[2], ('Ca 2p', 'Ca2p', 'Ca'), 'xps-ca2p')):
                for alias in aliases:
                    page.evaluate("([id,label])=>{App.doc.elements.find(e=>e.id===id).chart.data.source_info.block_label=label;}", [chart_id, alias])
                    page.evaluate('id=>{PeakFitting.open(id);}', chart_id)
                    self.assertEqual(page.get_by_test_id('peak-fit-template').input_value(), template_id)
                    page.locator('.ui-modal-overlay').last.locator('.ui-modal-close').click()
            page.evaluate('id=>{PeakFitting.report(id);}', ids[0])
            page.wait_for_function("""() => {const e=document.querySelector('[data-testid="xps-report-summary"]');
                return e&&(e.dataset.complete||e.dataset.error);}""", timeout=90000)
            summary = page.get_by_test_id('xps-report-summary')
            self.assertEqual(summary.get_attribute('data-complete'), 'true', summary.inner_text())
            for chart_id, template_id in ((ids[1], 'xps-k2p'), (ids[2], 'xps-ca2p')):
                fit = page.evaluate('id=>App.doc.elements.find(e=>e.id===id).chart.fit', chart_id)
                self.assertEqual(fit['spec']['template_id'], template_id)
                self.assertGreater(fit['result']['r_squared'], .98)
            self.assertEqual(summary.get_by_test_id('xps-report-unfitted').count(), 0)
            # A zero-height result needs both boundary and S/N explanations.
            carbon_fit = page.evaluate('id=>App.doc.elements.find(e=>e.id===id).chart.fit', ids[0])
            satellite = next(c for c in carbon_fit['components'] if 'π–π*' in c['label'])
            self.assertLess(satellite['area_percent'], .1)
            self.assertIn('height', satellite['bounds_hit'])
            row = summary.locator('tbody tr').filter(has_text='π–π*').first
            for text in ('低信噪比', '顶界', '高度'):
                self.assertIn(text, row.inner_text())
            page.locator('.ui-modal-overlay').last.locator('.ui-modal-close').click()
            page.evaluate('id=>{PeakFitting.open(id);}', ids[0])
            row = page.locator('.peak-fit-results tbody tr').filter(has_text='π–π*')
            for text in ('低于 3', '顶界', '高度'):
                self.assertIn(text, row.inner_text())
            page.get_by_role('button', name='重新拟合', exact=True).click()
            page.wait_for_function("""() => document.querySelector('.peak-fit-stats').textContent.includes('区域 SNR') &&
                !document.querySelector('.peak-fit-status').textContent.includes('正在拟合')""")
            for text in ('低于 3', '顶界', '高度'):
                self.assertIn(text, row.inner_text())
        finally:
            page.context.close()

    def test_53_xps_report_skips_unconfirmed_elements_and_undoes_once(self):
        path = INSTRUMENT_FIXTURES / 'vamas_4899130_3rd.vms'
        if not path.is_file(): self.skipTest('缺少公开多区域 VAMAS 样例')
        page = self.open_page(1280, 900)
        try:
            self._open_instrument(page, path)
            nitrogen = page.locator('[data-xps-element="N"]')
            self.assertTrue(nitrogen.is_checked())
            nitrogen.uncheck()
            self._finish_instrument(page)
            before = page.evaluate("() => App.doc.elements.filter(e => e.type === 'chart')")
            self.assertTrue(all('N' not in c['chart']['data']['source_info']['elements']['confirmed']
                                for c in before))
            history_before = page.evaluate('App.doc.history.length')
            carbon_id = next(c['id'] for c in before if 'C1s' in c['name'].replace(' ', ''))
            page.evaluate('id => { PeakFitting.report(id); }', carbon_id)
            page.wait_for_function("""() => {const e=document.querySelector('[data-testid="xps-report-summary"]');
                return e&&(e.dataset.complete||e.dataset.error);}""", timeout=90000)
            summary = page.get_by_test_id('xps-report-summary')
            self.assertEqual(summary.get_attribute('data-complete'), 'true', summary.inner_text())
            after = page.evaluate("() => App.doc.elements.filter(e => e.type === 'chart')")
            nitrogen_chart = next(c for c in after if 'N1s' in c['name'].replace(' ', ''))
            self.assertNotIn('fit', nitrogen_chart['chart'])
            fitted_regions = {c['name'].replace(' ', '').lower() for c in after if c['chart'].get('fit')}
            self.assertEqual(fitted_regions, {'c1s', 'o1s'}, summary.inner_text())
            unfit = summary.get_by_test_id('xps-report-unfitted').all_inner_texts()
            self.assertTrue(any('N1s：未拟合' in value and
                                '元素未确认：N（可在元素核验中勾选后重新运行）' in value
                                for value in unfit), unfit)
            self.assertEqual(page.evaluate('App.doc.history.length'), history_before + 1)
            page.locator('.ui-modal-overlay').last.get_by_role('button', name='关闭', exact=True).click()
            page.locator('#btn-undo').click()
            page.wait_for_function("() => App.doc.elements.filter(e => e.chart && e.chart.fit).length===0")
            restored = page.evaluate("() => App.doc.elements.filter(e => e.type === 'chart')")
            self.assertEqual(restored, before)
        finally:
            page.context.close()

    def test_44_user_template_reopens_constraints_and_report_default(self):
        path = INSTRUMENT_FIXTURES / 'vamas_4899130_3rd.vms'
        if not path.is_file(): self.skipTest('缺少公开 VAMAS 样例')
        page = self.open_page(1280, 900)
        template_id = None
        try:
            self._open_instrument(page, path)
            self._finish_instrument(page)
            chart_id = page.evaluate(r"() => App.doc.elements.find(e => e.chart && /C\s*1s/i.test(e.name)).id")
            page.evaluate('id => { PeakFitting.open(id); }', chart_id)
            page.locator('[data-testid="peak-fit-template"]').select_option('xps-c1s-carbon')
            expression = page.locator('[data-testid="peak-fit-position-1"]')
            expression.fill('A+1.5#0.2')
            original = page.locator('[data-testid="peak-fit-rules"]').inner_text()
            count = page.locator('.peak-fit-component-row').count()
            page.get_by_role('button', name='保存为我的模板', exact=True).click()
            page.locator('[data-testid="xps-template-name"]').fill('UI v19 model')
            page.locator('[data-testid="xps-template-default"]').check()
            page.locator('.ui-modal-overlay').last.get_by_role('button', name='保存', exact=True).click()
            page.wait_for_selector('[data-testid="xps-template-name"]', state='detached')
            option = page.locator('[data-testid="peak-fit-template"] optgroup[label="我的模板"] option').last
            template_id = option.get_attribute('value')[5:]
            page.locator('.ui-modal-overlay').last.locator('.ui-modal-close').click()
            other = page.evaluate('''id => {
              const copy=JSON.parse(JSON.stringify(App.doc.elements.find(e=>e.id===id)));
              copy.id += '-template-copy'; copy.name += ' other'; App.doc.elements.push(copy); return copy.id;
            }''', chart_id)
            page.evaluate('id => { PeakFitting.open(id); }', other)
            user = page.locator('[data-testid="peak-fit-template"] optgroup[label="我的模板"] option')
            user.first.wait_for(state='attached')
            page.locator('[data-testid="peak-fit-template"]').select_option('user:' + template_id)
            self.assertEqual(page.locator('.peak-fit-component-row').count(), count)
            self.assertEqual(page.locator('[data-testid="peak-fit-position-1"]').input_value(), 'A+1.5#0.2')
            self.assertEqual(page.locator('[data-testid="peak-fit-rules"]').inner_text(), original)
            page.locator('.ui-modal-overlay').last.locator('.ui-modal-close').click()
            page.evaluate('id => { PeakFitting.report(id); }', chart_id)
            page.wait_for_selector('[data-testid="xps-report-summary"][data-complete="true"]', timeout=90000)
            spec = page.evaluate('id => App.doc.elements.find(e=>e.id===id).chart.fit.spec', chart_id)
            self.assertEqual(spec['user_template'], template_id)
            self.assertIn('我的模板 ' + template_id, page.locator('[data-testid="xps-report-summary"]').inner_text())
            self.assertEqual(page.evaluate('id => App.doc.elements.find(e=>e.id===id).chart.data.source_info.user_template', chart_id), template_id)
            page.locator('.ui-modal-overlay').last.locator('.ui-modal-close').click()
            page.evaluate('id => { PeakFitting.open(id); }', chart_id)
            page.locator('[data-testid="peak-fit-template"] optgroup[label="我的模板"] option').first.wait_for(state='attached')
            page.get_by_test_id('peak-fit-template').select_option('xps-c1s-carbon')
            page.get_by_test_id('peak-fit-auto').click()
            page.wait_for_function("() => document.querySelector('.peak-fit-stats').textContent.includes('区域 SNR') && !document.querySelector('.peak-fit-status').textContent.includes('正在拟合')")
            page.get_by_role('button',name='确认并写入图表',exact=True).click()
            page.wait_for_selector('[data-testid="peak-fit-dialog"]',state='detached')
            info=page.evaluate('id => App.doc.elements.find(e=>e.id===id).chart.data.source_info',chart_id)
            self.assertNotIn('user_template',info)
        finally:
            if template_id:
                page.request.delete(self.server.base + '/api/xps/user-templates', data={'id': template_id})
            page.context.close()

    def test_45_peak_model_history_keyboard_locks_and_schemes(self):
        path = INSTRUMENT_FIXTURES / 'vamas_4899130_3rd.vms'
        if not path.is_file(): self.skipTest('缺少公开 VAMAS 样例')
        page = self.open_page(1280, 900)
        try:
            self._open_instrument(page, path)
            self._finish_instrument(page)
            chart_id = page.evaluate(r"() => App.doc.elements.find(e => e.chart && /C\s*1s/i.test(e.name)).id")
            before = page.evaluate('App.doc.history.length')
            page.evaluate('id => { PeakFitting.open(id); }', chart_id)
            page.locator('[data-testid="peak-fit-template"]').select_option('xps-c1s-carbon')
            center = lambda i: float(page.locator('.peak-fit-component-row').nth(i).locator('td').nth(2).locator('input').input_value())
            original = center(0)
            marker = page.locator('[data-testid="peak-fit-center-0"]')
            box = marker.bounding_box()
            page.mouse.move(box['x'] + box['width']/2, box['y'] + box['height']/2)
            page.mouse.down()
            page.mouse.move(box['x'] + box['width']/2 + 3, box['y'] + box['height']/2, steps=3)
            page.mouse.up()
            moved = center(0)
            self.assertNotEqual(moved, original)
            page.get_by_test_id('peak-fit-undo').click()
            self.assertEqual(center(0), original)
            page.get_by_test_id('peak-fit-redo').click()
            self.assertEqual(center(0), moved)
            page.get_by_test_id('peak-fit-position-1').fill('A+0.4')
            page.get_by_test_id('peak-fit-dialog').focus()
            follower = center(1)
            page.keyboard.press('ArrowLeft')
            self.assertEqual(center(1), follower)
            self.assertIn('关系约束', page.locator('.peak-fit-status').inner_text())
            page.get_by_test_id('peak-fit-center-0').click()
            old = center(0)
            page.keyboard.press('ArrowLeft')
            self.assertAlmostEqual(center(0), old-.05, places=2)
            self.assertAlmostEqual(center(1), center(0)+.4, delta=.011)  # Both displayed values round to 0.01 eV.
            page.keyboard.press('Control+z')
            self.assertEqual(center(0), old)
            page.keyboard.press('Control+y')
            self.assertAlmostEqual(center(0), old-.05, places=2)
            page.wait_for_timeout(510)  # Start a distinct burst beyond the specified 500 ms merge interval.
            burst_start=center(0)
            page.keyboard.press('ArrowRight')
            page.keyboard.press('ArrowRight')
            self.assertAlmostEqual(center(0),burst_start+.1,places=2)
            page.keyboard.press('Control+z')
            self.assertEqual(center(0),burst_start)
            page.get_by_test_id('peak-fit-lock-center-0').click()
            locked = center(0)
            page.get_by_role('button',name='重新拟合',exact=True).click()
            page.wait_for_function("() => document.querySelector('.peak-fit-stats').textContent.includes('区域 SNR') && !document.querySelector('.peak-fit-status').textContent.includes('正在拟合')")
            self.assertAlmostEqual(center(0), locked, places=2)
            page.get_by_role('button',name='存为方案 A',exact=True).click()
            page.get_by_test_id('peak-fit-lock-center-0').click()
            page.get_by_test_id('peak-fit-dialog').focus()
            page.keyboard.press('ArrowLeft')
            page.get_by_role('button',name='重新拟合',exact=True).click()
            page.wait_for_function("() => !document.querySelector('.peak-fit-status').textContent.includes('正在拟合')")
            page.get_by_role('button',name='存为方案 B',exact=True).click()
            comparison = page.get_by_test_id('peak-fit-model-comparison')
            for label in ('R²','reduced χ²','BIC','AIC','自由参数数','面积 %','经验分级'):
                self.assertIn(label,comparison.inner_text())
            self.assertEqual(comparison.locator('svg').count(),2)
            page.get_by_role('button',name='采用此方案 A',exact=True).click()
            self.assertAlmostEqual(center(0),locked,places=2)
            self.assertEqual(page.get_by_test_id('peak-fit-lock-center-0').get_attribute('aria-pressed'),'true')
            self.assertEqual(page.evaluate('App.doc.history.length'),before)
            page.get_by_role('button',name='确认并写入图表',exact=True).click()
            page.wait_for_selector('[data-testid="peak-fit-dialog"]',state='detached')
            saved=page.evaluate('id => App.doc.elements.find(e=>e.id===id).chart.fit',chart_id)
            self.assertTrue(saved['spec']['components'][0]['center']['fixed'])
            self.assertIn('bic',saved['result'])
            page.evaluate('id => { PeakFitting.open(id); }',chart_id)
            self.assertEqual(page.get_by_test_id('peak-fit-lock-center-0').get_attribute('aria-pressed'),'true')
            page.get_by_role('button',name='重新拟合',exact=True).click()
            page.wait_for_function("() => document.querySelector('.peak-fit-stats').textContent.includes('区域 SNR') && !document.querySelector('.peak-fit-status').textContent.includes('正在拟合')")
            page.get_by_role('button',name='确认并写入图表',exact=True).click()
            page.wait_for_selector('[data-testid="peak-fit-dialog"]',state='detached')
            reopened=page.evaluate('id => App.doc.elements.find(e=>e.id===id).chart.fit.spec.charge_correction',chart_id)
            self.assertEqual(reopened['shift'],saved['spec']['charge_correction']['shift'])
            self.assertEqual(reopened['measured_position_eV'],saved['spec']['charge_correction']['measured_position_eV'])
        finally:
            page.context.close()

    def test_46_xps_comparison_overlay_difference_and_undo(self):
        path = INSTRUMENT_FIXTURES / 'vamas_4899130_3rd.vms'
        if not path.is_file(): self.skipTest('缺少公开 VAMAS 样例')
        page = self.open_page(1280,900)
        try:
            self._open_instrument(page,path)
            self._finish_instrument(page)
            ids=page.evaluate('''() => {
              const el=App.doc.elements.find(e=>e.chart && /C\\s*1s/i.test(e.name));
              const copy=JSON.parse(JSON.stringify(el)); copy.id+='-compare'; copy.name+=' B';
              copy.chart.data.inline.rows.forEach(row=>row[1]*=1.2); App.doc.elements.push(copy);
              return [el.id,copy.id];
            }''')
            page.evaluate("() => App.commit([{op:'set_doc_title',title:'comparison fixture'}],{label:'comparison fixture',source:'user'})")
            page.locator('#tab-layers').click()
            page.locator('.layer-row[data-id="%s"]'%ids[0]).click()
            page.locator('.layer-row[data-id="%s"]'%ids[1]).click(modifiers=['Control'])
            page.locator('#tab-props').click()
            button=page.get_by_role('button',name='XPS 对比图…',exact=True)
            button.wait_for(state='visible')
            before=page.evaluate('App.doc.elements')
            history=page.evaluate('App.doc.history.length')
            for mode in ('overlay','difference'):
                button.click()
                page.get_by_test_id('xps-compare-mode').select_option(mode)
                page.get_by_role('button',name='生成对比图',exact=True).click()
                page.wait_for_selector('[data-testid="xps-compare-dialog"]',state='detached')
                charts=page.evaluate('App.doc.elements')
                self.assertEqual(len(charts),len(before)+1)
                created=next(e for e in charts if e['id'] not in {e['id'] for e in before})
                self.assertEqual(created['type'],'chart')
                self.assertIn('group',created['chart']['mapping'])
                self.assertEqual(created['chart']['data']['source_info']['xps_comparison']['parameters']['mode'],mode)
                self.assertEqual(page.evaluate('App.doc.history.length'),history+1)
                if mode=='difference':
                    self.assertTrue(any(row[2]=='零线' for row in created['chart']['data']['inline']['rows']))
                page.locator('#btn-undo').click()
                self.assertEqual(page.evaluate('App.doc.elements'),before)
        finally:
            page.context.close()

    def _check_xps_report_format(self, pattern, format_id):
        public = ROOT.parents[1] / '示例数据' / '仪器原始数据' / '01_XPS'
        path = next(public.glob(pattern), None)
        if path is None: self.skipTest('缺少公开 XPS 样例：' + pattern)
        page = self.open_page(1280,900)
        errors = []
        page.on('pageerror',lambda error: errors.append(str(error)))
        try:
            self._open_instrument(page,path)
            self._finish_instrument(page)
            before=page.evaluate("() => App.doc.elements.filter(e=>e.type==='chart')")
            self.assertTrue(before)
            self.assertTrue(all(c['chart']['data']['source_info']['instrument']['format_id']==format_id for c in before))
            history=page.evaluate('App.doc.history.length')
            page.evaluate('id => { PeakFitting.report(id); }', before[0]['id'])
            page.wait_for_function("() => {const e=document.querySelector('[data-testid=\"xps-report-summary\"]');return e&&(e.dataset.complete||e.dataset.error);}",timeout=90000)
            summary=page.get_by_test_id('xps-report-summary')
            self.assertEqual(summary.get_attribute('data-complete'),'true',summary.inner_text())
            after=page.evaluate("() => App.doc.elements.filter(e=>e.type==='chart')")
            fitted=[e for e in after if e['chart'].get('fit')]
            unfit=summary.get_by_test_id('xps-report-unfitted').all_inner_texts()
            def narrow(c):
                import re
                label=c['chart']['data']['source_info'].get('block_label',c['name'])
                data=c['chart']['data']['inline']; xi=data['columns'].index(c['chart']['mapping']['x'])
                xs=[row[xi] for row in data['rows']]
                return not re.search(r'wide|survey|全谱|宽谱|^su1s$',label,re.I) and max(xs)-min(xs)<500
            narrow_count=sum(narrow(c) for c in before)
            self.assertEqual(len(fitted)+len(unfit),len(before),summary.inner_text())
            self.assertTrue(fitted or unfit)
            self.assertTrue(all('未拟合（' in reason and len(reason.split('（')[1])>2 for reason in unfit))
            if fitted:
                corrections=[e['chart']['fit']['spec']['charge_correction'] for e in fitted]
                self.assertEqual(len({c['shift'] for c in corrections}),1)
                c1=next(c for c in corrections if c.get('reference_region')=='C 1s' or c.get('measured_position_eV') is not None)
                measured=c1.get('measured_position_eV')
                self.assertIsNotNone(measured)
                self.assertAlmostEqual(c1['shift'],c1['target_eV']-measured)
                self.assertLess(abs(c1['shift']),15,'Binding-energy charge shift should not compensate an unconverted kinetic axis')
                if '动能轴' in path.name:
                    self.assertTrue(all('energy_conversion' in c['chart']['data']['source_info']['instrument'] for c in before))
                self.assertEqual(page.evaluate('App.doc.history.length'),history+1)
            else:
                self.assertIn('未校正',summary.inner_text())
                self.assertEqual(page.evaluate('App.doc.history.length'),history)
            evidence=ROOT/'docs/optimization/xps-v19-v2'
            evidence.mkdir(parents=True,exist_ok=True)
            (evidence/(format_id+'-'+path.suffix.lstrip('.')+'-'+str(narrow_count)+'.json')).write_text(json.dumps({
                'file':str(path),'format':format_id,'fitted':[{'region':c['name'],'r2':c['chart']['fit']['result']['r_squared'],
                 'delta':c['chart']['fit']['spec']['charge_correction']} for c in fitted],
                'unfitted':unfit,'summary':summary.inner_text(),'errors':errors},ensure_ascii=False,indent=2),encoding='utf-8')
            self.assertEqual(errors,[])
            summary.get_by_role('button',name='导出合并 CSV',exact=True).wait_for()
            page.locator('.ui-modal-overlay').last.get_by_role('button',name='关闭',exact=True).click()
            if fitted:
                page.locator('#btn-undo').click()
                self.assertEqual(page.evaluate("() => App.doc.elements.filter(e=>e.type==='chart')"),before)
        finally:
            page.context.close()

    def test_47_xps_report_phi(self):
        self._check_xps_report_format('*.spe','phi_spe')

    def test_48_xps_report_specs(self):
        self._check_xps_report_format('*.sle','specs_sle')

    def test_49_xps_report_thermo(self):
        self._check_xps_report_format('*.xlsx','thermo_avantage')

    def test_50_xps_report_vamas_binding(self):
        self._check_xps_report_format('*未荷电校正.vms','vamas')

    def test_51_xps_report_vamas_kinetic(self):
        self._check_xps_report_format('*动能轴.vms','vamas')

    def test_28_legacy_spectra_and_battery_csvs_use_instrument_flow(self):
        fixtures = ROOT / "docs" / "optimization" / "instruments" / "fixtures"
        cases = [
            (INSTRUMENT_FIXTURES / "emsa_4986420_JRCNM62001a.msa", "emsa_msa", "eds"),
            (fixtures / "andi_18254686_B_201.CDF", "andi_cdf", "gcms"),
            (fixtures / "chi_it_ecat_mit.txt", "chi_text_cv", "amperometric"),
            (fixtures / "landt_21631502_cycle.csv", "land_text", "battery_cycle"),
            (fixtures / "neware_21631502.csv", "neware_text", "battery_cycle"),
        ]
        page = self.open_page(1280, 900)
        for path, format_id, technique in cases:
            if not path.is_file():
                self.skipTest("缺少仪器样本：" + path.name)
            self._open_instrument(page, path)
            self.assertEqual(page.locator('[data-step="instrument"]').count(), 1,
                             path.name + " 未进入仪器向导")
            self._finish_instrument(page)
            chart = page.evaluate("""format => App.doc.elements.filter(el =>
              el && el.type === 'chart' && el.chart.data.source_info &&
              el.chart.data.source_info.instrument.format_id === format).slice(-1)[0]""",
              format_id)
            self.assertIsNotNone(chart, path.name + " 未创建仪器图表")
            self.assertEqual(chart["chart"]["data"]["source_info"]["instrument"]["technique"],
                             technique)
            self.assertTrue(chart["chart"]["mapping"].get("x"))
            self.assertTrue(chart["chart"]["mapping"].get("y"))
        page.context.close()


    def test_57_series_report_elements_bic_export_and_one_undo(self):
        import csv, io
        path = INSTRUMENT_FIXTURES / 'vamas_4899130_3rd.vms'
        if not path.is_file(): self.skipTest('缺少公开 VAMAS 样例')
        page = self.open_page(1440, 1000)
        try:
            self._open_instrument(page, path)
            self._finish_instrument(page)
            first = page.evaluate("() => App.doc.elements.filter(e=>e.chart).map(e=>e.id)")
            # Start with real saved fits, then remove N at series verification to catch stale results.
            page.evaluate(r"""async () => {
              const c=App.doc.elements.find(e=>e.chart && /C\s*1s/i.test(e.name));
              await PeakFitting.report(c.id);
            }""")
            page.locator('.ui-modal-overlay').last.get_by_role('button',name='关闭',exact=True).click()
            self._open_instrument(page, path)
            page.locator('[data-wizard-action="next"]').click()
            self.goto_step(page, 4)  # Instrument introduction precedes the canvas step.
            page.locator('input[name="wizard-place"]').nth(1).check()
            self.goto_step(page, 5)
            page.locator('[data-wizard-action="create"]').click()
            self.wait_overlays(page, 0, timeout=30000)
            page.evaluate("""async first => {
              for (const e of App.doc.elements.filter(e=>e.chart && !first.includes(e.id))) {
                const d=e.chart.data.inline, xi=d.columns.indexOf(e.chart.mapping.x);
                d.rows.forEach(row=>row[xi]+=0.6);
                e.chart.data.source_info.series_test_manual_shift_eV=0.6;
                const fp=e.chart.data.source_info.value_fingerprint;
                if(fp) fp.sha256=FigDiagram.hash(d);
              }
              await App.commit([{op:'set_doc_title',title:'公开样例两次导入，第二份人为 +0.6 eV'}],
                {label:'系列公开样例与明确的人为位移',source:'user'});
            }""", first)
            before = page.evaluate("() => App.doc.elements.filter(e=>e.chart)")
            self.assertEqual(len(before), 2*len(first))
            self.assertEqual(len({e['chart']['data']['source_info']['import_batch_id'] for e in before}), 2)
            chart_id=next(e['id'] for e in before if 'C1s' in e['name'].replace(' ',''))
            page.locator('#tab-layers').click()
            page.locator('.layer-row[data-id="%s"]'%chart_id).click()
            page.locator('#tab-props').click()
            history=page.evaluate('App.doc.history.length')
            page.get_by_role('button',name='XPS 系列报告…',exact=True).click()
            dialog=page.locator('[data-testid="xps-series-dialog"]')
            files=dialog.locator('[data-testid="xps-series-file"]')
            self.assertEqual(files.count(),2)
            self.assertEqual(sum(files.nth(i).is_checked() for i in range(2)),1)
            for i in range(2):
                files.nth(i).check()
                dialog.locator('[data-testid="xps-series-confirmed"]').nth(i).fill('C, O, Au')
            page.get_by_role('button',name='核验并计算系列报告',exact=True).click()
            try: page.wait_for_selector('[data-testid="xps-series-summary"]',timeout=120000)
            except Exception: self.fail(dialog.locator('[data-testid="xps-series-status"]').inner_text())
            summary=page.locator('[data-testid="xps-series-summary"]')
            self.assertIn('同一区域对所有文件使用同一模板',summary.inner_text())
            self.assertGreater(summary.locator('[data-testid="xps-series-bic"]').count(),0)
            self.assertGreater(summary.locator('[data-testid="xps-series-reason"]').count(),0)
            self.assertIn('全部共享',summary.inner_text())
            self.assertEqual(page.evaluate('App.doc.history.length'),history)
            self.assertEqual(page.evaluate("() => App.doc.elements.filter(e=>e.chart)"),before)
            if not page.evaluate('Boolean(globalThis.XpsFigures && XpsFigures.build)'):
                self.assertTrue(summary.locator('[data-testid="xps-series-figures"]').is_disabled())
                self.assertIn('投稿组图模块未加载',summary.inner_text())
            # Contract stub only; the publication renderer belongs to the other worker.
            page.evaluate("""() => { globalThis.XpsFigures={build:async options=>{
              globalThis.seriesFigureOptions=options; return {figures:[{id:'fixture',title:'fixture',kind:'fit'}]};
            }}; }""")
            summary.locator('[data-testid="xps-series-exceptions"]').first.fill('')
            summary.locator('[data-testid="xps-series-recalculate"]').first.click()
            page.wait_for_function("() => document.querySelector('[data-testid=\"xps-series-summary\"] [data-testid=\"xps-series-status\"]').textContent.includes('手动例外重算')",timeout=60000)
            summary.locator('[data-testid="xps-series-write-recommended"]').click()
            page.wait_for_function("() => /已写入|写入失败/.test(document.querySelector('[data-testid=\"xps-series-summary\"] [data-testid=\"xps-series-status\"]').textContent)",timeout=30000)
            self.assertIn('已写入',summary.locator('[data-testid="xps-series-status"]').inner_text())
            self.assertEqual(page.evaluate('App.doc.history.length'),history+1)
            fitted=page.evaluate("() => App.doc.elements.filter(e=>e.chart && e.chart.fit)")
            self.assertGreaterEqual(len(fitted),2)
            self.assertTrue(any(e['chart']['fit']['spec']['fit_mode']=='global' for e in fitted))
            self.assertTrue(all(not e['chart']['fit']['result'].get('uncertainty') for e in fitted))
            for e in page.evaluate("() => App.doc.elements.filter(e=>e.chart)"):
                self.assertEqual(e['chart']['data']['source_info']['elements']['confirmed'],['C','O','Au'])
                self.assertIn('Au',e['chart']['data']['source_info']['elements']['added'])
                if e['chart']['data']['source_info']['block_label'].replace(' ','').lower()=='n1s':
                    self.assertNotIn('fit',e['chart'])
                    self.assertFalse(any(name.startswith('Component: ') for name in e['chart']['data']['inline']['columns']))
            for region in {e['chart']['data']['source_info']['block_label'] for e in fitted}:
                self.assertEqual(len({e['chart']['fit']['spec']['template_id'] for e in fitted
                    if e['chart']['data']['source_info']['block_label']==region}),1)
            with page.expect_download() as download: summary.locator('[data-testid="xps-series-csv"]').click()
            raw=Path(download.value.path()).read_bytes()
            self.assertTrue(raw.startswith(b'\xef\xbb\xbf'))
            rows=list(csv.DictReader(io.StringIO(raw.decode('utf-8-sig'))))
            self.assertEqual(len(rows),sum(len(e['chart']['fit']['components']) for e in fitted))
            for key in ['fit_mode','offset_exceptions','conflicts','charge_reference','charge_target_eV','charge_shift','source_sha256']:
                self.assertIn(key,rows[0])
            self.assertTrue(any(r['fit_mode']=='global' for r in rows))
            self.assertEqual(len({r['import_batch_id'] for r in rows}),2)
            self.assertTrue(all(r['charge_reference'] and r['charge_target_eV']=='284.8' for r in rows))
            with page.expect_download() as download: summary.locator('[data-testid="xps-series-methods"]').click()
            methods=Path(download.value.path()).read_text(encoding='utf-8')
            self.assertIn('外来碳 C 1s',methods)
            self.assertIn('offset_exceptions',methods)
            self.assertIn('English methods',methods)
            summary.locator('[data-testid="xps-series-figures"]').click()
            page.wait_for_function('Boolean(globalThis.seriesFigureOptions)')
            options=page.evaluate('globalThis.seriesFigureOptions')
            self.assertEqual(set(options['chartIds']),{e['id'] for e in fitted})
            self.assertEqual(options['residual'],False)
            self.assertEqual(options['includeSurvey'],True)
            page.locator('.ui-modal-overlay').last.get_by_role('button',name='关闭',exact=True).click()
            page.locator('#btn-undo').click()
            page.wait_for_function("expected => App.doc.elements.filter(e=>e.chart && e.chart.fit).length===expected",
                arg=sum(bool(e['chart'].get('fit')) for e in before))
            self.assertEqual(page.evaluate("() => App.doc.elements.filter(e=>e.chart)"),before)
        finally: page.context.close()

    def test_58_template_candidates_and_au_custom_charge_reference(self):
        page=self.open_page(1440,1000)
        try:
            path=INSTRUMENT_FIXTURES/'vamas_4899130_3rd.vms'
            if not path.is_file(): self.skipTest('缺少公开 VAMAS 样例')
            self._open_instrument(page,path)
            self._finish_instrument(page)
            recommendations=page.evaluate(r"""async () => {
              const x=Array.from({length:401},(_,i)=>280+i*.05);
              const symmetric=x.map((v,i)=>20+150*Math.exp(-4*Math.log(2)*((v-284.8)/1.15)**2)+.12*Math.sin(i*2.33));
              const asym=x.map((v,i)=>20+150*(1+(2*(v-284.5))**2)**(-(v<284.5?1.3:.5))+.12*Math.sin(i*2.33));
              return [await PeakFitting.recommendTemplate('C 1s',['C'],{x,y:symmetric}),
                await PeakFitting.recommendTemplate('C 1s',['C'],{x,y:asym})];
            }""")
            self.assertEqual(recommendations[0]['templateId'],'xps-c1s-merged-284p8')
            # Asymmetric chemical-state identifiability is model dependent: require inspectable evidence.
            for recommendation in recommendations:
                self.assertEqual({c['id'] for c in recommendation['candidates']},
                    {'xps-c1s-carbon-metal','xps-c1s-merged-284p8'})
                self.assertTrue(all(isinstance(c['bic'],(int,float)) and c['k']>0 for c in recommendation['candidates']))
                self.assertIn('BIC',recommendation['reason'])
            chart_id=page.evaluate(r"""async () => {
              const c=JSON.parse(JSON.stringify(App.doc.elements.find(e=>e.chart)));
              c.id=FigDoc.uid('au-reference-test'); c.name='Au 4f'; delete c.parent_id;
              const d=c.chart.data.inline, xi=d.columns.indexOf(c.chart.mapping.x), yi=d.columns.indexOf(c.chart.mapping.y);
              d.rows=Array.from({length:321},(_,i)=>{
                const x=78+i*.05, row=new Array(d.columns.length).fill(null); row[xi]=x;
                row[yi]=10+150*Math.exp(-4*Math.log(2)*((x-85.2)/.9)**2)+112.5*Math.exp(-4*Math.log(2)*((x-88.87)/.9)**2)+.08*Math.sin(i*2.31);
                return row;
              });
              c.chart.data.source_info.block_label='Au 4f';
              c.chart.data.source_info.elements.confirmed=['C','Au'];
              if(c.chart.data.source_info.value_fingerprint) c.chart.data.source_info.value_fingerprint.sha256=FigDiagram.hash(d);
              await App.commit([{op:'add_element',element:c}],{label:'已知 +1.2 eV 的 Au 标准合成谱',source:'user'});
              return c.id;
            }""")
            page.evaluate('id => { PeakFitting.open(id); }',chart_id)
            page.locator('[data-testid="peak-fit-reference"]').select_option('au')
            page.locator('[data-testid="peak-fit-apply-reference"]').click()
            self.assertIn('-1.20',page.locator('[data-testid="peak-fit-charge-delta"]').inner_text())
            with page.expect_response('**/api/fit/peaks') as response:
                page.locator('[data-testid="peak-fit-auto"]').click()
            self.assertTrue(response.value.json()['ok'])
            page.wait_for_function("() => document.querySelector('.peak-fit-stats').textContent.includes('区域 SNR')",timeout=30000)
            with page.expect_download() as download: page.locator('[data-testid="peak-fit-download-methods"]').click()
            text=Path(download.value.path()).read_text(encoding='utf-8')
            self.assertIn('Au 4f7/2',text)
            self.assertIn('Δ=-1.2000',text)
            self.assertIn('84.0000 eV',text)
            page.locator('[data-testid="peak-fit-reference"]').select_option('custom')
            page.locator('[data-testid="peak-fit-reference-region"]').select_option('Au 4f')
            page.locator('[data-testid="peak-fit-reference-target"]').fill('83.5')
            page.locator('[data-testid="peak-fit-apply-reference"]').click()
            self.assertIn('-1.70',page.locator('[data-testid="peak-fit-charge-delta"]').inner_text())
            with page.expect_response('**/api/fit/peaks') as response:
                page.locator('[data-testid="peak-fit-auto"]').click()
            self.assertTrue(response.value.json()['ok'])
            page.wait_for_function("() => document.querySelector('.peak-fit-stats').textContent.includes('区域 SNR') && !document.querySelector('.peak-fit-status').textContent.includes('正在拟合')",timeout=30000)
            with page.expect_download() as download: page.locator('[data-testid="peak-fit-download-methods"]').click()
            text=Path(download.value.path()).read_text(encoding='utf-8')
            self.assertIn('自定义 Au 4f',text)
            self.assertIn('Δ=-1.7000',text)
            self.assertIn('83.5000 eV',text)
            page.get_by_role('button',name='确认并写入图表',exact=True).click()
            page.wait_for_selector('[data-testid="peak-fit-dialog"]',state='detached')
            saved=page.evaluate('id => App.doc.elements.find(e=>e.id===id).chart',chart_id)
            self.assertEqual(saved['fit']['spec']['charge_correction']['reference_type'],'custom')
            self.assertAlmostEqual(saved['data']['source_info']['instrument']['charge_correction']['shift'],-1.7)
            # Replacing a saved correction must use the preserved raw axis, not add the new Δ twice.
            page.evaluate('id => { PeakFitting.open(id); }',chart_id)
            page.locator('[data-testid="peak-fit-reference"]').select_option('au')
            page.locator('[data-testid="peak-fit-apply-reference"]').click()
            with page.expect_response('**/api/fit/peaks') as response:
                page.locator('[data-testid="peak-fit-auto"]').click()
            self.assertTrue(response.value.json()['ok'])
            page.wait_for_function("() => !document.querySelector('.peak-fit-status').textContent.includes('正在拟合')")
            page.get_by_role('button',name='确认并写入图表',exact=True).click()
            page.wait_for_selector('[data-testid="peak-fit-dialog"]',state='detached')
            replaced=page.evaluate('id => App.doc.elements.find(e=>e.id===id).chart',chart_id)
            data=replaced['data']['inline']
            self.assertAlmostEqual(data['rows'][0][data['columns'].index(replaced['mapping']['x'])],76.8)
            self.assertAlmostEqual(data['rows'][0][data['columns'].index('Original '+replaced['mapping']['x'])],78)
            self.assertAlmostEqual(replaced['fit']['spec']['charge_correction']['shift'],-1.2)
        finally: page.context.close()

    def test_59_series_report_real_figures_include_survey_and_single_undo(self):
        page = self.open_page(1440, 1000)
        try:
            groups = []
            raw = (INSTRUMENT_FIXTURES / 'vamas_4899130_3rd.vms').read_bytes()
            for number in (1, 2):
                path = Path(self.fixtures) / ('series-figures-%s.vms' % number)
                # Distinct real source hashes, with unchanged measured values.
                path.write_bytes(raw + b'\n' * number)
                before = page.evaluate('App.doc.elements.filter(e=>e.chart).map(e=>e.id)')
                self._open_instrument(page, path)
                page.locator('[data-wizard-action="next"]').click()
                self.goto_step(page, 4)
                # The class shares a viewer: start a new canvas before adding sample two.
                if before:
                    page.locator('input[name="wizard-place"]').nth(0 if number == 1 else 1).check()
                self.goto_step(page, 5)
                page.locator('[data-wizard-action="create"]').click()
                self.wait_overlays(page, 0, timeout=30000)
                ids = page.evaluate('before=>App.doc.elements.filter(e=>e.chart&&!before.includes(e.id)).map(e=>e.id)', before)
                self.assertEqual(len(ids), 3)
                groups.append(ids)

            # This public fixture has only narrow spectra. Declare test surveys assembled
            # from its measured blocks, preserving each source hash; these are not acquired surveys.
            survey_ids = page.evaluate(r"""async groups => {
              const operations=[], ids=[];
              for (const group of groups) {
                const sources=group.map(id=>FigDoc.get(App.doc,id));
                const survey=JSON.parse(JSON.stringify(sources[0]));
                survey.id=FigDoc.uid('series-test-survey');survey.parent_id=null;survey.children=[];
                survey.name='Survey (assembled test fixture)';survey.style={};
                survey.transform={x:0,y:0,w:180,h:100,rotation:0};
                survey.chart.data.inline={columns:['BE','Intensity'],rows:sources.flatMap(el=>{
                  const c=el.chart,d=c.data.inline;
                  return d.rows.map(row=>[row[d.columns.indexOf(c.mapping.x)],row[d.columns.indexOf(c.mapping.y)]]);
                })};
                survey.chart.data.source_info.block_label='Survey';
                survey.chart.data.source_info.test_fixture='assembled measured narrow blocks, not an acquired survey';
                survey.chart.mapping={x:'BE',y:'Intensity'};
                survey.chart.characterization={technique:'XPS',x_reverse:true,curves:[]};
                ids.push(survey.id);operations.push({op:'add_element',element:survey});
              }
              await App.commit(operations,{label:'Declared series test surveys'});return ids;
            }""", groups)
            page.locator('#tab-layers').click()
            page.locator('.layer-row[data-id="%s"]' % groups[0][0]).click()
            page.locator('#tab-props').click()
            page.get_by_role('button', name='XPS 系列报告…', exact=True).click()
            dialog = page.locator('[data-testid="xps-series-dialog"]')
            files = dialog.locator('[data-testid="xps-series-file"]')
            self.assertEqual(files.count(), 2)
            for i in range(2):
                files.nth(i).check()
                dialog.locator('[data-testid="xps-series-confirmed"]').nth(i).fill('C, O')
            page.get_by_role('button', name='核验并计算系列报告', exact=True).click()
            page.wait_for_selector('[data-testid="xps-series-summary"]', timeout=120000)
            summary = page.locator('[data-testid="xps-series-summary"]')
            self.assertTrue(summary.locator('[data-testid="xps-series-figures"]').is_disabled())
            summary.locator('[data-testid="xps-series-write-recommended"]').click()
            page.wait_for_function("() => document.querySelector('[data-testid=\"xps-series-summary\"] [data-testid=\"xps-series-status\"]').textContent.includes('已写入')")
            originals = page.evaluate('App.doc.elements')
            canvas = page.evaluate('App.doc.canvas')
            history = page.evaluate('App.doc.history.length')
            fitted_ids = {e['id'] for e in originals if e.get('chart', {}).get('fit')}
            self.assertEqual(len(fitted_ids), 4)
            self.assertTrue(all(sid not in fitted_ids for sid in survey_ids))

            # Use the real button and renderer: the caller supplies fitted narrow ids only.
            summary.locator('[data-testid="xps-series-figures"]').click()
            page.wait_for_function('(n)=>App.doc.history.length===n+1', arg=history)
            self.assertIn('已生成 3 张投稿组图', summary.inner_text())
            generated = page.evaluate(r"""before => App.doc.elements.filter(e=>!before.includes(e.id)&&e.chart)
              .map(e=>({id:e.id,fit:!!e.chart.fit,source:e.chart.data.source_info.xps_figures}))""",
                [e['id'] for e in originals])
            surveys = [e for e in generated if e['source']['kind'] == 'survey']
            regions = [e for e in generated if e['source']['kind'] == 'region']
            self.assertEqual(len(surveys), 1)
            self.assertEqual({s['chart_id'] for s in surveys[0]['source']['sources']}, set(survey_ids))
            self.assertEqual(len({s['sha256'] for s in surveys[0]['source']['sources']}), 2)
            self.assertEqual(len(regions), 4)
            self.assertEqual({e['source']['region'] for e in regions}, {'c1s', 'o1s'})
            self.assertEqual({e['source']['source_chart_id'] for e in regions}, fitted_ids)
            self.assertTrue(all(e['fit'] for e in regions))
            panels = page.evaluate(r"""before => App.doc.elements.filter(e=>!before.includes(e.id)&&e.type==='panel'&&!e.parent_id)
              .map(e=>({name:e.name,rows:e.panelLayout.rows,cols:e.panelLayout.cols}))""",
                [e['id'] for e in originals])
            self.assertEqual({p['name'] for p in panels}, {'XPS survey', 'C1s', 'O1s'})
            self.assertEqual(len(panels), 3)
            self.assertTrue(all((p['rows'], p['cols']) == (1, 2) for p in panels if p['name'] != 'XPS survey'))
            self.assertEqual(page.evaluate('(n)=>App.doc.elements.slice(0,n)', len(originals)), originals)
            page.locator('.ui-modal-overlay').last.get_by_role('button', name='关闭', exact=True).click()
            page.locator('#btn-undo').click()
            page.wait_for_function('(n)=>App.doc.elements.length===n', arg=len(originals))
            self.assertEqual(page.evaluate('App.doc.elements'), originals)
            self.assertEqual(page.evaluate('App.doc.canvas'), canvas)
        finally:
            page.context.close()


if __name__ == "__main__":
    unittest.main()
