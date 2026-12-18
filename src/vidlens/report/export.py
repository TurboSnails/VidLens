"""Markdown 报告导出器：HTML 预览与 zip 打包。

MarkdownReportExporter 实现 stages.ReportExporter 协议：
- preview_html()：用 markdown-it-py 渲染安全 HTML，图片地址改写
- zip_bytes()：打包 report.md 与 images/ 目录
"""

from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path

from markdown_it import MarkdownIt


def _make_md_renderer() -> MarkdownIt:
    """创建禁用原始 HTML、启用表格的 Markdown 渲染器。"""
    # 'commonmark' 预设包含基础 Markdown 规则
    # html=False 禁止原始 HTML 块（防止 XSS）
    # 'table' 插件额外启用 GFM 表格
    return MarkdownIt("commonmark", {"html": False}).enable("table")


# 预编译：匹配 <img> 标签（自闭合，markdown-it 输出格式）
_IMG_TAG_RE = re.compile(r"<img\b(?:[^>]*)/?>")


def _process_img_tags(html: str, job_id: str) -> str:
    """改写本地图片路径；屏蔽外部图片（以 alt 文本替代）。

    markdown-it 输出的 img 标签示例：
        <img src="images/F01.jpg" alt="F01 · 00:00" />
        <img src="https://external.com/img.png" alt="外部图片" />

    - src 以 "images/" 开头 → 改写为 /api/jobs/{job_id}/files/report/images/<name>
    - 其他 src（外部链接）→ 仅显示 alt 文本，不渲染为可加载的图片元素
    """

    def replace_img(m: re.Match[str]) -> str:
        tag = m.group(0)
        src_m = re.search(r'\bsrc="([^"]*)"', tag)
        if not src_m:
            # 无 src 属性：直接屏蔽
            alt_m = re.search(r'\balt="([^"]*)"', tag)
            return str(alt_m.group(1)) if alt_m else ""
        src = src_m.group(1)
        if src.startswith("images/"):
            fname = src[len("images/") :]
            new_src = f"/api/jobs/{job_id}/files/report/images/{fname}"
            return tag.replace(f'src="{src}"', f'src="{new_src}"')
        # 外部图片：用 alt 文本（或空字符串）替代，不渲染图片元素
        alt_m = re.search(r'\balt="([^"]*)"', tag)
        return str(alt_m.group(1)) if alt_m else ""

    return _IMG_TAG_RE.sub(replace_img, html)


class MarkdownReportExporter:
    """实现 stages.ReportExporter 协议。"""

    def preview_html(self, markdown: str, job_id: str) -> str:
        """渲染为安全 HTML，图片地址改写为 /api/jobs/{job_id}/files/report/images/<文件名>。

        - 禁用原始 HTML（html=False）：防止 <script>、内联事件等执行
        - markdown-it 'commonmark' 预设自动拒绝 javascript: 链接（不生成可点击锚点）
        - 外部图片（src 不以 images/ 开头）不渲染为图片元素，仅显示 alt 文本
        """
        md = _make_md_renderer()
        html = md.render(markdown)
        html = _process_img_tags(html, job_id)
        return html

    def zip_bytes(self, job_dir: Path) -> bytes:
        """打包 job_dir/report/report.md 与 job_dir/report/images/ 为 zip 字节流。

        zip 内路径：
        - report.md
        - images/<文件名>

        解压后图片路径可直接显示（相对 report.md 同级）。
        """
        report_dir = job_dir / "report"
        buf = io.BytesIO()

        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            # report.md
            report_md = report_dir / "report.md"
            if report_md.exists():
                zf.write(report_md, "report.md")

            # images/
            images_dir = report_dir / "images"
            if images_dir.exists():
                for img_path in sorted(images_dir.iterdir()):
                    if img_path.is_file():
                        zf.write(img_path, f"images/{img_path.name}")

        return buf.getvalue()
