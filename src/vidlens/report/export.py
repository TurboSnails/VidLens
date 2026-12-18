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


# 预编译：匹配 img src 中的相对路径 images/<文件名>
_IMG_SRC_RE = re.compile(r'src="images/([^"]+)"')


class MarkdownReportExporter:
    """实现 stages.ReportExporter 协议。"""

    def preview_html(self, markdown: str, job_id: str) -> str:
        """渲染为安全 HTML，图片地址改写为 /api/jobs/{job_id}/files/report/images/<文件名>。

        - 禁用原始 HTML（html=False）：防止 <script>、内联事件等执行
        - markdown-it 'commonmark' 预设自动拒绝 javascript: 链接（不生成可点击锚点）
        """
        md = _make_md_renderer()
        html = md.render(markdown)
        # 将 src="images/F01.jpg" 改写为完整 API 路径
        html = _IMG_SRC_RE.sub(
            lambda m: f'src="/api/jobs/{job_id}/files/report/images/{m.group(1)}"',
            html,
        )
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
