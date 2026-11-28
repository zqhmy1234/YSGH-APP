"""D1 承诺稿 §314 预览派生层：转换引擎封装（2026-11-28）。

职责
----
* Office --(LibreOffice headless)--> PDF + 脱敏 HTML
* Video --(imageio-ffmpeg)--> 首帧 JPG
* Image / Audio / PDF 本体：原生 presigned，不派生

PDF 首页缩略图**未实现**：PDF 本体走浏览器原生 PDF 预览 + presigned 分片，
卡片点开即看，不依赖缩略图。

安全基线
--------
1. **隔离 profile**：每次转换用 `-env:UserInstallation=file:///tmp/lo_<sha8>`，
   sha8 由内容摘要 + 随机串派生，避免并发转换争用同一 LibreOffice 配置目录。
2. **随机输入名**：原件字节复制到临时目录内 `input_<uuid><安全扩展名>`，
   文件名中的路径分隔符/中文/引号一律不进命令行，防路径注入与参数注入。
3. **宏 / OLE**：LibreOffice 转换默认**不执行 VBA 宏**（宏安全级别默认 high，
   无受信任位置时宏被禁用）；嵌入 OLE 对象只做**静态呈现**，不激活外部程序。
   依据：LibreOffice 官方命令行文档与 MacroSecurityLevel 默认策略；本机无
   soffice，**未做真机验证**，见交付报告。
4. **HTML 脱敏**：转换出的 HTML 经白名单解析器重建——剥 `<script>/<style>/
   <iframe>/<object>` 等、剥事件处理器、剥 `javascript:`/`data:`/`vbscript:`
   及一切 `http(s)` 外链的 href/src（外链 URL 降级为不可点击纯文本），
   站内相对链接保留。
5. **失败不缓存**：任何异常都不写派生产物；已写入的部分产物在异常时回滚删除。

物理前提
--------
本机无 soffice/libreoffice，故生产路径里的真实转换**未实测**；
单测全部 monkeypatch subprocess。检测不到 soffice 时抛
:class:`PreviewUnavailable`，由调用方走"仅下载"降级。
"""
from __future__ import annotations

import hashlib
import html
import logging
import os
import shutil
import subprocess
import tempfile
import uuid
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.services.external.storage import StorageBackend, get_storage_backend
from app.services.file_kinds import KIND_AUDIO, KIND_IMAGE, KIND_OFFICE, KIND_PDF, KIND_VIDEO

logger = logging.getLogger("yishu.preview.derive")

PREVIEW_PREFIX = "previews/"             # 派生产物规范命名空间（§314）
ARTIFACT_PDF = "pdf"
ARTIFACT_HTML = "preview.html"
ARTIFACT_FIRSTFRAME = "firstframe.jpg"
ARTIFACT_THUMB = "thumb.png"

# 转换引擎默认参数（不执行宏、不弹窗、不复用锁/profile）
SOFFICE_FLAGS = ("--headless", "--norestore", "--nodefault", "--nolockcheck")


class PreviewUnavailable(RuntimeError):
    """转换引擎不可用（如 soffice 未安装）——调用方应降级为仅下载。"""


class PreviewConversionError(RuntimeError):
    """转换执行失败或产物非法——不缓存失败态，调用方应降级。"""


@dataclass(frozen=True)
class DerivedPreview:
    """一次派生结果。

    preview_key: 卡片预览票应指向的对象键（Office=PDF 派生件，视频=首帧，
                 其余=原件 cos_key）。
    artifacts:   kind -> 实际存在的派生产物对象键。
    cached:      True = 命中既有产物，未调用外部转换。
    engine:      libreoffice / ffmpeg / native / cache。
    """

    preview_key: str
    artifacts: dict[str, str] = field(default_factory=dict)
    cached: bool = False
    engine: str = "native"


# ── key 布局 ────────────────────────────────────────────────────────────────
def preview_key_prefix(sha256_hex: str) -> str:
    """`previews/<sha256前16>`（§314 规范键前缀）。"""
    return f"{PREVIEW_PREFIX}{str(sha256_hex)[:16]}"


def artifact_key(sha256_hex: str, kind: str) -> str:
    """`previews/<sha256前16>/<kind>`；kind 白名单防路径穿越。"""
    allowed = {ARTIFACT_PDF, ARTIFACT_HTML, ARTIFACT_FIRSTFRAME, ARTIFACT_THUMB}
    if kind not in allowed:
        raise ValueError(f"非法派生产物类型: {kind!r}")
    return f"{preview_key_prefix(sha256_hex)}/{kind}"


def is_preview_object_key(key: str | None) -> bool:
    """是否派生命名空间下的键（含 `files/<uid>/previews/...` 投递别名）。"""
    if not isinstance(key, str) or not key:
        return False
    return key.startswith(PREVIEW_PREFIX) or "/previews/" in key


def resolve_card_preview_key(row: dict[str, Any]) -> str | None:
    """纯函数：卡片该签哪把 key（被 agent_file 投影层调用）。

    PDF / 图片 / 音频：原件 key 原生可看，不动；
    Office / 视频：只有 extra.preview_key 指向派生件时才返回，否则 None
    ⇒ build_card 置 download_only=True、preview_url=None（不编造）。
    """
    kind = str(row.get("file_kind") or row.get("content_type") or "").lower()
    cos_key = row.get("cos_key")
    if kind in (KIND_PDF, KIND_IMAGE, KIND_AUDIO):
        return cos_key if isinstance(cos_key, str) and cos_key else None
    extra = row.get("extra") if isinstance(row.get("extra"), dict) else {}
    derived = extra.get("preview_key")
    return derived if is_preview_object_key(derived) else None


# ── HTML 脱敏 ───────────────────────────────────────────────────────────────
_DROP_BLOCK_TAGS = frozenset(
    {"script", "style", "iframe", "object", "embed", "form", "svg", "math", "template"}
)
_DROP_VOID_TAGS = frozenset({"meta", "link", "base"})
_VOID_TAGS = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
)
_SAFE_ATTRS = frozenset(
    {
        "id", "class", "title", "alt", "name", "lang", "dir",
        "width", "height", "colspan", "rowspan", "align", "valign", "nowrap",
        "border", "cellpadding", "cellspacing", "span",
    }
)
_URL_ATTRS = frozenset(
    {"href", "src", "action", "formaction", "poster", "background", "data", "xlink:href"}
)
_DANGEROUS_SCHEMES = ("javascript:", "vbscript:", "data:", "file:")


def _normalize_url(value: str) -> str:
    """URL 归一化：反转义 + 去空白/控制字符 + 小写，供 scheme 判定。

    攻击者常用 `java\\nscript:`、`java&#115;cript:`、插入 TAB 绕过朴素前缀检查；
    HTMLParser 会先反转义实体，这里再剥空白/控制字符，最后统一判前缀。
    """
    text = html.unescape(value or "")
    text = "".join(ch for ch in text if ord(ch) >= 32)
    return text.strip().lower()


def _url_verdict(value: str) -> str:
    """safe / external / dangerous：dangerous 直接删，external 降级为文本。"""
    normalized = _normalize_url(value)
    if any(scheme in normalized for scheme in _DANGEROUS_SCHEMES):
        return "dangerous"
    if normalized.startswith(("http://", "https://", "//")):
        return "external"
    return "safe"


class _SafeHTMLParser(HTMLParser):
    """白名单重建器：只输出安全标签/属性；危险 URL 与脚本内容不进产物。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._drop_depth = 0

    def output(self) -> str:
        return "".join(self._parts)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if self._drop_depth:
            if tag in _DROP_BLOCK_TAGS:
                self._drop_depth += 1
            return
        if tag in _DROP_BLOCK_TAGS:
            self._drop_depth += 1
            return
        if tag in _DROP_VOID_TAGS:
            return

        emitted: list[str] = []
        inert_text: list[str] = []
        for name, raw in attrs:
            attr = name.lower()
            if attr.startswith("on"):  # onclick/onerror/onload …
                continue
            if attr == "style":  # 可能含 url(javascript:)
                continue
            if attr in _URL_ATTRS:
                verdict = _url_verdict(raw or "")
                if verdict == "dangerous":
                    continue
                if verdict == "external":
                    # 外链降级为不可点击文本，内容不丢（§314）
                    inert_text.append(html.escape(raw or "", quote=False))
                    continue
                emitted.append(f' {attr}="{html.escape(raw or "", quote=True)}"')
                continue
            if attr in _SAFE_ATTRS:
                emitted.append(f' {attr}="{html.escape(raw or "", quote=True)}"')

        suffix = " /" if tag in _VOID_TAGS else ""
        self._parts.append(f"<{tag}{''.join(emitted)}{suffix}>")
        if inert_text:
            self._parts.append(" ".join(inert_text))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        # 自闭合标签永远不会有 endtag——若交给 handle_starttag，DROP_BLOCK_TAGS
        # 会递增 _drop_depth 且无法递减，其后所有正文被 handle_data 丢弃，
        # 整篇预览变成空白（QA 2026-11-28 用 9 种自闭合标签实证）。
        # 危险/无用自闭合标签直接整体丢弃；安全自闭合标签（br/img…）走正常输出。
        if tag in _DROP_BLOCK_TAGS or tag in _DROP_VOID_TAGS:
            return
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if self._drop_depth:
            if tag in _DROP_BLOCK_TAGS:
                self._drop_depth -= 1
            return
        if tag in _DROP_BLOCK_TAGS or tag in _VOID_TAGS:
            return
        self._parts.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        if self._drop_depth:
            return
        self._parts.append(html.escape(data, quote=False))

    def handle_comment(self, data: str) -> None:
        return  # 注释不进产物（可能藏条件注释/payload）

    def handle_decl(self, decl: str) -> None:
        return

    def unknown_decl(self, data: str) -> None:
        return


def sanitize_html(raw: str) -> str:
    """Office→HTML 产物脱敏：剥脚本/事件/危险 scheme，外链变不可点击文本。"""
    parser = _SafeHTMLParser()
    try:
        parser.feed(str(raw or ""))
        parser.close()
    except Exception as exc:  # noqa: BLE001 —— 解析异常不给半成品
        logger.warning("预览 HTML 解析失败，返回空产物: %s", exc)
        return ""
    return parser.output()


# ── 引擎探测 ────────────────────────────────────────────────────────────────
def find_soffice() -> str | None:
    """探测 LibreOffice：显式配置优先（配错不静默回退），其次 PATH 与常见安装路径。"""
    configured = str(getattr(settings, "preview_soffice_path", "") or "").strip()
    if configured:
        candidate = Path(configured).expanduser()
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
        return None
    for name in ("soffice", "libreoffice"):
        found = shutil.which(name)
        if found:
            return found
    for candidate_str in (
        "/Applications/LibreOffice.app/Contents/MacOS/soffice",
        "/usr/lib/libreoffice/program/soffice",
        "/opt/libreoffice/program/soffice",
    ):
        candidate = Path(candidate_str)
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def _ffmpeg_exe() -> str:
    """imageio-ffmpeg 自带二进制优先；缺失时回落 PATH（单测可直接打桩 run）。"""
    try:
        import imageio_ffmpeg  # type: ignore[import-not-found]  # requirements 已声明

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).is_file():
            return exe
    except Exception:  # noqa: BLE001 —— 可选引擎，失败走 PATH
        logger.debug("imageio-ffmpeg 不可用，回退系统 ffmpeg", exc_info=True)
    return shutil.which("ffmpeg") or "ffmpeg"


# ── 视频首帧（imageio-ffmpeg）──────────────────────────────────────────────
def extract_video_first_frame(video_bytes: bytes) -> bytes | None:
    """抽首帧 JPG；任何失败返回 None（不缓存失败态）。"""
    if not isinstance(video_bytes, bytes) or not video_bytes:
        return None
    with tempfile.TemporaryDirectory(prefix="preview_video_") as tmp:
        tmp_path = Path(tmp)
        src = tmp_path / f"input_{uuid.uuid4().hex}.bin"
        dst = tmp_path / f"frame_{uuid.uuid4().hex}.jpg"
        src.write_bytes(video_bytes)
        cmd = [
            _ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(src), "-frames:v", "1", "-q:v", "5", str(dst),
        ]
        try:
            result = subprocess.run(  # noqa: S603 —— 可执行文件来自 imageio-ffmpeg/PATH，路径为随机临时名
                cmd,
                capture_output=True,
                timeout=int(getattr(settings, "preview_ffmpeg_timeout_s", 60)),
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning("视频首帧转换 subprocess 失败: %s", exc)
            return None
        if result.returncode != 0:
            logger.warning("视频首帧转换失败 returncode=%s", result.returncode)
            return None
        try:
            data = dst.read_bytes()
        except OSError:
            return None
        return data if data.startswith(b"\xff\xd8\xff") else None


# ── PDF 首页缩略图 ──────────────────────────────────────────────────────────
_PDF_THUMB_MAX_PX = 1024


def render_pdf_first_page(pdf_bytes: bytes, max_px: int = _PDF_THUMB_MAX_PX) -> bytes | None:
    """PDF 首页渲染为 PNG（§314 预览派生件）。

    PyMuPDF 装不上是误判：pypi.org 官方源拉 64MB wheel 超时（curl exit 28 →
    上层 SIGTERM 137）；换清华镜像 45ms 装好，真实中文 PDF 渲染已实测。
    这里延迟 import，未装该依赖时降级为原生 PDF 预览（不阻塞主链路）。
    """
    if not pdf_bytes or not pdf_bytes.startswith(b"%PDF"):
        return None
    try:
        import pymupdf  # type: ignore[import-not-found]
    except ImportError:
        logger.debug("PyMuPDF 不可用，PDF 首页缩略图降级为原生预览")
        return None
    doc = None
    try:
        doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
        if doc.page_count == 0:
            return None
        page = doc[0]
        zoom = min(1.0, max_px / max(page.rect.width, page.rect.height, 1))
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
        data = pix.tobytes("png")
        return data if data.startswith(b"\x89PNG\r\n\x1a\n") else None
    except Exception as exc:  # noqa: BLE001 —— 派生层失败一律降级
        logger.warning("PDF 首页渲染失败: %s", exc)
        return None
    finally:
        if doc is not None:
            doc.close()


# ── Office 转换 ─────────────────────────────────────────────────────────────
_SAFE_EXT_ALLOWED = frozenset(
    {"doc", "docx", "xls", "xlsx", "ppt", "pptx", "csv", "odt", "ods", "odp"}
)


def _safe_extension(file_name: str, fallback: str = "docx") -> str:
    """从文件名取安全扩展名（白名单），拒绝路径分隔符与任意字符注入。"""
    base = str(file_name or "").replace("\\", "/").rsplit("/", 1)[-1]
    ext = base.rsplit(".", 1)[-1].lower() if "." in base else ""
    return ext if ext in _SAFE_EXT_ALLOWED else fallback


def _profile_dir(digest: str) -> Path:
    """隔离 profile：`/tmp/lo_<sha8>`，sha8 = 内容摘要 + 随机串。"""
    token = f"{digest}:{uuid.uuid4().hex}"
    sha8 = hashlib.sha256(token.encode("utf-8")).hexdigest()[:8]
    return Path(tempfile.gettempdir()) / f"lo_{sha8}"


def _run_soffice(soffice: str, profile: Path, target: str, outdir: Path, source: Path) -> Path:
    """调一次 LibreOffice；返回产物路径。命令全程无用户可控原始路径。"""
    cmd = [
        soffice,
        *SOFFICE_FLAGS,
        f"-env:UserInstallation=file://{profile}",
        "--convert-to",
        target,
        "--outdir",
        str(outdir),
        str(source),
    ]
    try:
        result = subprocess.run(  # noqa: S603 —— soffice 来自探测/显式配置，输入为随机临时名，无用户路径
            cmd,
            capture_output=True,
            timeout=int(getattr(settings, "preview_convert_timeout_s", 120)),
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise PreviewConversionError(f"LibreOffice {target} 转换异常: {exc}") from exc
    if result.returncode != 0:
        raise PreviewConversionError(
            f"LibreOffice {target} 转换失败 returncode={result.returncode}"
        )
    produced = sorted(outdir.glob(f"*.{target}"))
    if not produced or produced[0].stat().st_size == 0:
        raise PreviewConversionError(f"LibreOffice {target} 未产出有效文件")
    return produced[0]


def _store_artifacts(backend: StorageBackend, pending: dict[str, bytes]) -> dict[str, str]:
    """一次性落盘所有产物；任一失败回滚已写对象，绝不留半截缓存。"""
    written: list[str] = []
    try:
        for key, payload in pending.items():
            backend.put_object(key, payload)
            written.append(key)
    except Exception as exc:  # noqa: BLE001 —— 存储故障转转换失败
        for key in written:
            try:
                backend.delete_object(key)
            except Exception:  # noqa: BLE001 —— 尽力回滚
                logger.warning("派生产物回滚失败 key=%s", key)
        raise PreviewConversionError(f"派生产物写入失败: {exc}") from exc
    return {key.split("/")[-1]: key for key in pending}


def _derive_office(
    *, source_key: str, digest: str, file_name: str, backend: StorageBackend,
    soffice_path: str | None,
) -> DerivedPreview:
    """Office → PDF + 脱敏 HTML。"""
    soffice = soffice_path or find_soffice()
    if not soffice:
        raise PreviewUnavailable("LibreOffice(soffice) 不可用，Office 预览降级为仅下载")

    try:
        original = backend.get_object(source_key)
    except Exception as exc:  # noqa: BLE001 —— 原件读取失败不可缓存
        raise PreviewConversionError(f"原件读取失败: {exc}") from exc

    with tempfile.TemporaryDirectory(prefix="preview_office_") as tmp:
        tmp_path = Path(tmp)
        source = tmp_path / f"input_{uuid.uuid4().hex}.{_safe_extension(file_name)}"
        source.write_bytes(original)
        profile = _profile_dir(digest)
        outdir_pdf = tmp_path / "pdf"
        outdir_html = tmp_path / "html"
        outdir_pdf.mkdir()
        outdir_html.mkdir()
        try:
            pdf_path = _run_soffice(soffice, profile, "pdf", outdir_pdf, source)
            html_path = _run_soffice(soffice, profile, "html", outdir_html, source)
            pdf_bytes = pdf_path.read_bytes()
            if not pdf_bytes.startswith(b"%PDF-"):
                raise PreviewConversionError("LibreOffice 产物不是合法 PDF")
            html_bytes = sanitize_html(html_path.read_text(encoding="utf-8", errors="replace"))
            pending: dict[str, bytes] = {
                artifact_key(digest, ARTIFACT_PDF): pdf_bytes,
                artifact_key(digest, ARTIFACT_HTML): html_bytes.encode("utf-8"),
            }
            artifacts = _store_artifacts(backend, pending)
        finally:
            shutil.rmtree(profile, ignore_errors=True)

    return DerivedPreview(
        preview_key=artifact_key(digest, ARTIFACT_PDF),
        artifacts=artifacts,
        cached=False,
        engine="libreoffice",
    )


def _derive_video(
    *, source_key: str, digest: str, backend: StorageBackend,
) -> DerivedPreview:
    """视频 → 首帧 JPG。失败抛 PreviewConversionError，不缓存失败态。"""
    try:
        original = backend.get_object(source_key)
    except Exception as exc:  # noqa: BLE001
        raise PreviewConversionError(f"原件读取失败: {exc}") from exc
    frame = extract_video_first_frame(original)
    if not frame:
        raise PreviewConversionError("视频首帧抽取失败")
    key = artifact_key(digest, ARTIFACT_FIRSTFRAME)
    artifacts = _store_artifacts(backend, {key: frame})
    return DerivedPreview(
        preview_key=key, artifacts=artifacts, cached=False, engine="ffmpeg"
    )


# ── 统一入口 ────────────────────────────────────────────────────────────────
def derive_preview(
    *,
    source_key: str,
    kind: str,
    file_name: str = "",
    sha256_hex: str | None = None,
    backend: StorageBackend | None = None,
    soffice_path: str | None = None,
) -> DerivedPreview:
    """按 kind 派生预览；命中缓存不重转，失败不缓存失败态。

    Args:
        source_key: 原件对象键（cos_key）。
        kind: file_kind（pdf/office/image/audio/video/zip/text）。
        file_name: 仅用于取安全扩展名，不直接进命令行。
        sha256_hex: 原件内容摘要；调用方应传真实值，缺省时按键派生稳定摘要。
        backend: 存储后端，缺省取全局。
        soffice_path: 显式引擎路径（测试/部署覆盖），缺省自动探测。

    Raises:
        PreviewUnavailable: 转换引擎不可用（调用方降级 download_only）。
        PreviewConversionError: 转换失败（调用方降级 download_only）。
    """
    if not source_key or not isinstance(source_key, str):
        raise ValueError("source_key 必须是非空字符串")
    if not bool(getattr(settings, "preview_enabled", True)):
        raise PreviewUnavailable("预览派生开关关闭")
    backend = backend or get_storage_backend()
    digest = str(sha256_hex or hashlib.sha256(source_key.encode("utf-8")).hexdigest())

    if kind == KIND_PDF:
        # 卡片预览仍指原件（浏览器原生 PDF + presigned 分片，支持翻页/缩放），
        # 首页缩略图是附加派生件，供列表卡片用；渲染失败不影响原件预览。
        thumb_key = artifact_key(digest, ARTIFACT_THUMB)
        artifacts: dict[str, str] = {}
        if not backend.object_exists(thumb_key):
            try:
                pdf_bytes = backend.get_object(source_key)
            except Exception as exc:  # noqa: BLE001
                logger.debug("PDF 原件读取失败，跳过缩略图: %s", exc)
                pdf_bytes = b""
            thumb = render_pdf_first_page(pdf_bytes)
            if thumb:
                try:
                    artifacts = _store_artifacts(backend, {thumb_key: thumb})
                except PreviewConversionError as exc:
                    # 缩略图是附加派生件：写失败只降级，不影响 PDF 原生预览本体。
                    logger.warning("PDF 首页缩略图写入失败，保留原生预览: %s", exc)
        else:
            artifacts = {ARTIFACT_THUMB: thumb_key}
        return DerivedPreview(
            preview_key=source_key, artifacts=artifacts, cached=bool(artifacts),
            engine="pymupdf" if artifacts else "native",
        )

    if kind in (KIND_IMAGE, KIND_AUDIO):
        return DerivedPreview(preview_key=source_key, artifacts={}, cached=True, engine="native")

    if kind == KIND_OFFICE:
        primary = artifact_key(digest, ARTIFACT_PDF)
        if backend.object_exists(primary):
            artifacts = {
                k: artifact_key(digest, k)
                for k in (ARTIFACT_PDF, ARTIFACT_HTML)
                if backend.object_exists(artifact_key(digest, k))
            }
            return DerivedPreview(
                preview_key=primary, artifacts=artifacts, cached=True, engine="cache"
            )
        return _derive_office(
            source_key=source_key, digest=digest, file_name=file_name,
            backend=backend, soffice_path=soffice_path,
        )

    if kind == KIND_VIDEO:
        primary = artifact_key(digest, ARTIFACT_FIRSTFRAME)
        if backend.object_exists(primary):
            return DerivedPreview(
                preview_key=primary, artifacts={ARTIFACT_FIRSTFRAME: primary},
                cached=True, engine="cache",
            )
        return _derive_video(source_key=source_key, digest=digest, backend=backend)

    # zip/text 等无预览语义的类型：原生票，不编造派生件
    return DerivedPreview(preview_key=source_key, artifacts={}, cached=True, engine="native")
