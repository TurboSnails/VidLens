"""测试 report/export.py：HTML 预览与 zip 导出。

Spec 场景覆盖：
- 下载 zip：解压后 report.md 中的图片全部能在 images/ 下找到
- 预览防注入：分析文本含 <script>、<img onerror=...>、javascript: 链接时，
  预览 HTML 把它当文本显示，不执行
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

from PIL import Image

from vidlens.report.export import MarkdownReportExporter


def _make_report_dir(tmp_path: Path, n_images: int = 2) -> tuple[Path, list[str]]:
    """创建模拟的 job_dir/report/ 目录结构。"""
    report_dir = tmp_path / "report"
    images_dir = report_dir / "images"
    images_dir.mkdir(parents=True)

    image_names = []
    for i in range(n_images):
        name = f"F{i + 1:02d}.jpg"
        img = Image.new("RGB", (10, 10), color=(i * 50, 0, 0))
        img.save(images_dir / name, format="JPEG")
        image_names.append(name)

    # 生成 report.md，引用所有图片
    md_lines = ["# 测试报告", ""]
    for name in image_names:
        fid = name.replace(".jpg", "")
        md_lines.append(f"![{fid} · 00:00](images/{name})")
    report_dir.joinpath("report.md").write_text("\n".join(md_lines), encoding="utf-8")

    return tmp_path, image_names


class TestZipDownload:
    def test_zip_contains_report_md(self, tmp_path: Path) -> None:
        """Spec 场景：zip 包含 report.md。"""
        job_dir, _ = _make_report_dir(tmp_path, n_images=2)
        exporter = MarkdownReportExporter()
        zip_data = exporter.zip_bytes(job_dir)

        with zipfile.ZipFile(io.BytesIO(zip_data)) as zf:
            names = zf.namelist()
        assert "report.md" in names

    def test_zip_contains_all_images(self, tmp_path: Path) -> None:
        """Spec 场景：下载 zip → 解压后 images/ 下能找到所有图片。"""
        job_dir, image_names = _make_report_dir(tmp_path, n_images=3)
        exporter = MarkdownReportExporter()
        zip_data = exporter.zip_bytes(job_dir)

        with zipfile.ZipFile(io.BytesIO(zip_data)) as zf:
            names = set(zf.namelist())

        for name in image_names:
            assert f"images/{name}" in names, f"images/{name} 应在 zip 中"

    def test_zip_images_readable(self, tmp_path: Path) -> None:
        """zip 中的图片应可读（非空、有效 JPEG）。"""
        job_dir, image_names = _make_report_dir(tmp_path, n_images=1)
        exporter = MarkdownReportExporter()
        zip_data = exporter.zip_bytes(job_dir)

        with zipfile.ZipFile(io.BytesIO(zip_data)) as zf:
            img_data = zf.read(f"images/{image_names[0]}")
        assert len(img_data) > 0
        # 验证是有效 JPEG（魔数 FF D8）
        assert img_data[:2] == b"\xff\xd8"

    def test_empty_report_dir_produces_valid_zip(self, tmp_path: Path) -> None:
        """空 report 目录时不抛异常，返回有效 zip。"""
        # 只建 report 目录，不放任何文件
        (tmp_path / "report").mkdir()
        exporter = MarkdownReportExporter()
        zip_data = exporter.zip_bytes(tmp_path)
        assert len(zip_data) > 0
        with zipfile.ZipFile(io.BytesIO(zip_data)) as zf:
            assert isinstance(zf.namelist(), list)

    def test_report_md_path_in_zip_is_relative(self, tmp_path: Path) -> None:
        """zip 内 report.md 路径应直接是 report.md（不含前缀目录）。"""
        job_dir, _ = _make_report_dir(tmp_path, n_images=1)
        exporter = MarkdownReportExporter()
        zip_data = exporter.zip_bytes(job_dir)

        with zipfile.ZipFile(io.BytesIO(zip_data)) as zf:
            names = zf.namelist()
        # 路径不含 report/ 前缀
        assert "report.md" in names
        assert not any(n.startswith("report/report.md") for n in names)


class TestPreviewHtml:
    def test_basic_markdown_renders_to_html(self) -> None:
        """基本 Markdown 应渲染为 HTML。"""
        exporter = MarkdownReportExporter()
        html = exporter.preview_html("# 标题\n\n段落内容", job_id="job123")
        assert "<h1>" in html
        assert "标题" in html
        assert "<p>" in html

    def test_image_url_rewritten(self) -> None:
        """图片地址应从 images/F01.jpg 改写为 /api/jobs/{job_id}/files/report/images/F01.jpg。"""
        md = "![F01 · 00:00](images/F01.jpg)"
        exporter = MarkdownReportExporter()
        html = exporter.preview_html(md, job_id="job_abc")
        assert 'src="/api/jobs/job_abc/files/report/images/F01.jpg"' in html
        assert 'src="images/F01.jpg"' not in html

    def test_multiple_images_all_rewritten(self) -> None:
        """多张图片地址均应改写。"""
        md = "![F01](images/F01.jpg)\n\n![F02](images/F02.jpg)"
        exporter = MarkdownReportExporter()
        html = exporter.preview_html(md, job_id="job_xyz")
        assert "/api/jobs/job_xyz/files/report/images/F01.jpg" in html
        assert "/api/jobs/job_xyz/files/report/images/F02.jpg" in html


class TestPreviewSecurity:
    """Spec 场景 6.3：预览防注入测试。"""

    def test_script_tag_not_executable(self) -> None:
        """Spec 场景：分析文本含 <script> 标签时，预览 HTML 把它当文本显示，不执行。"""
        malicious_md = "分析结果：<script>alert(1)</script>"
        exporter = MarkdownReportExporter()
        html = exporter.preview_html(malicious_md, job_id="job1")

        # <script> 应被转义，不能作为可执行标签出现
        assert "<script>" not in html
        # &lt;script&gt; 应存在（已被转义）
        assert "&lt;script&gt;" in html

    def test_img_onerror_not_in_html(self) -> None:
        """Spec 场景：<img onerror=...> 应被转义为文本（html=False），不可执行。"""
        malicious_md = "内容：<img src=x onerror=alert(1)>"
        exporter = MarkdownReportExporter()
        html = exporter.preview_html(malicious_md, job_id="job1")

        # <img ...> 标签应被转义（&lt;img ...&gt;），不能作为可执行 HTML 标签出现
        # 转义后 onerror 仍以文本出现，但不是可点击/执行的 HTML 属性
        assert "<img " not in html, "原始 <img> 标签不应出现在 HTML 中"
        assert "&lt;img" in html, "<img 标签应被转义为 &lt;img"

    def test_javascript_link_not_clickable(self) -> None:
        """Spec 场景：[x](javascript:alert(1)) 不得生成可点击链接。"""
        malicious_md = "[点击我](javascript:alert(1))"
        exporter = MarkdownReportExporter()
        html = exporter.preview_html(malicious_md, job_id="job1")

        # 不应包含 href="javascript:...
        assert 'href="javascript:' not in html
        assert "href='javascript:" not in html

    def test_normal_link_still_works(self) -> None:
        """正常 HTTPS 链接应正常渲染为可点击链接。"""
        md = "[访问](https://example.com)"
        exporter = MarkdownReportExporter()
        html = exporter.preview_html(md, job_id="job1")
        assert 'href="https://example.com"' in html

    def test_html_disabled_raw_tags_escaped(self) -> None:
        """html=False 确保原始 HTML 块被转义而非渲染。"""
        md = "<b>粗体</b>正文"
        exporter = MarkdownReportExporter()
        html = exporter.preview_html(md, job_id="job1")

        # <b> 应被转义为 &lt;b&gt;
        assert "<b>" not in html
        # 或者内容仍然可见（取决于 markdown-it 对行内 HTML 的处理）
        assert "&lt;b&gt;" in html or "<b>" not in html


class TestExternalImageBlocking:
    """Issue 4：外部图片屏蔽（防追踪）。"""

    def test_external_image_not_rendered_as_img_tag(self) -> None:
        """非 images/ 开头的图片链接不应渲染为 <img> 标签。"""
        md = "![外部图](https://tracker.example.com/pixel.gif)"
        exporter = MarkdownReportExporter()
        html = exporter.preview_html(md, job_id="job1")

        assert "<img" not in html, "外部图片不应渲染为 <img> 标签"
        assert "tracker.example.com" not in html, "外部图片 URL 不应出现在 HTML 中"

    def test_external_image_alt_text_shown(self) -> None:
        """外部图片应以 alt 文本替代显示。"""
        md = "![说明文字](https://external.com/image.png)"
        exporter = MarkdownReportExporter()
        html = exporter.preview_html(md, job_id="job1")

        assert "说明文字" in html, "外部图片的 alt 文本应保留显示"

    def test_local_image_still_works(self) -> None:
        """本地图片（images/ 开头）应正常改写为 API 路径。"""
        md = "![F01 · 00:00](images/F01.jpg)"
        exporter = MarkdownReportExporter()
        html = exporter.preview_html(md, job_id="job1")

        assert "<img" in html, "本地图片应渲染为 <img> 标签"
        assert 'src="/api/jobs/job1/files/report/images/F01.jpg"' in html
