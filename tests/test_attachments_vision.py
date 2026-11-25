"""真图直传多模态附件存储、纯画作无字兜底与原图按序读取测试。"""

from __future__ import annotations

import base64
import io
import json
import uuid

import pypdfium2 as pdfium
import pytest
from PIL import Image

from hakoniwa import attachments
from test_butler import FakeLLM, make_brain


def _make_png_bytes(width: int = 2400, height: int = 1600, color: tuple[int, int, int] = (242, 198, 92)) -> bytes:
    im = Image.new("RGBA", (width, height), (*color, 255))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _make_blank_pdf_bytes(pages: int = 6) -> bytes:
    doc = pdfium.PdfDocument.new()
    try:
        for _ in range(pages):
            page = doc.new_page(400, 600)
            page.close()
        buf = io.BytesIO()
        doc.save(buf)
        return buf.getvalue()
    finally:
        doc.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_image_ingest_encrypts_compressed_jpeg_and_skips_non_image(pool, clean, settings):
    model = FakeLLM(["サインカード 助手 SSP 1枚"])
    brain, _ = await make_brain(pool, settings, model)
    try:
        img_meta = await attachments.ingest(
            pool,
            brain.sealer,
            brain,
            "owner",
            "助手签卡_2400px.png",
            _make_png_bytes(2400, 1500),
        )
        md_meta = await attachments.ingest(
            pool,
            brain.sealer,
            brain,
            "owner",
            "备注.md",
            "这是纯文本备注，不含图片。".encode("utf-8"),
        )

        async with pool.acquire() as conn:
            img_row = await conn.fetchrow(
                "SELECT name, extracted, images_sealed FROM chat_attachments WHERE id = $1::uuid",
                img_meta["id"],
            )
            md_row = await conn.fetchrow(
                "SELECT images_sealed FROM chat_attachments WHERE id = $1::uuid",
                md_meta["id"],
            )
            assert img_row is not None and md_row is not None
            # 数据库存储必须是加密密文，绝不落盘明文 base64 或 JSON
            assert img_row["images_sealed"].startswith("enc:v1:")
            assert "image/jpeg" not in img_row["images_sealed"]
            assert md_row["images_sealed"] == ""

            loaded = await attachments.context_images(
                conn,
                brain.sealer,
                [md_meta["id"], img_meta["id"]],
            )
            assert len(loaded) == 1
            item = loaded[0]
            assert item["attachment_id"] == img_meta["id"]
            assert item["filename"] == "助手签卡_2400px.png"
            assert item["mime"] == "image/jpeg"
            raw_jpeg = base64.b64decode(item["b64"])
            with Image.open(io.BytesIO(raw_jpeg)) as decoded_im:
                assert decoded_im.format == "JPEG"
                assert max(decoded_im.size) == 1800
    finally:
        await brain.nenrin.aclose()


@pytest.mark.asyncio(loop_scope="session")
async def test_pure_illustration_without_text_uses_fallback_while_empty_text_still_errors(pool, clean, settings):
    # 第 1 次视觉返回空串（纯插画/无字照片），第 2 次扫描页返回空串，第 3、4 次模拟截断错误：
    # 空回复且 finish=length 时 llm.chat 会加大额度再要一次（d265b8b），两次都截断才算识别未完成
    model = FakeLLM(["", "   \n  ", {"empty": "length"}, {"empty": "length"}])
    brain, _ = await make_brain(pool, settings, model)
    try:
        pure_art = await attachments.ingest(
            pool,
            brain.sealer,
            brain,
            "owner",
            "示例街区夕阳插画.png",
            _make_png_bytes(1200, 900, (255, 160, 120)),
        )
        assert pure_art["method"] == "视觉识别"
        assert pure_art["preview"] == "[图片附件：画面无直接文字，请结合原图查看]"

        pure_pdf = await attachments.ingest(
            pool,
            brain.sealer,
            brain,
            "owner",
            "纯画集单页.pdf",
            _make_blank_pdf_bytes(pages=1),
        )
        assert "[图片附件：画面无直接文字，请结合原图查看]" in pure_pdf["preview"]

        async with pool.acquire() as conn:
            txt_ctx = await attachments.context_text(conn, brain.sealer, [pure_art["id"]])
            assert "[图片附件：画面无直接文字，请结合原图查看]" in txt_ctx
            imgs = await attachments.context_images(conn, brain.sealer, [pure_art["id"], pure_pdf["id"]])
            assert [x["attachment_id"] for x in imgs] == [pure_art["id"], pure_pdf["id"]]

        # 非图片的空白文本文件仍必须抛 AttachmentError("文件中没有识别到可读内容")
        with pytest.raises(attachments.AttachmentError, match="文件中没有识别到可读内容"):
            await attachments.ingest(
                pool,
                brain.sealer,
                brain,
                "owner",
                "空白笔记.txt",
                "   \n\t  ".encode("utf-8"),
            )

        # 截断或异常中断的视觉响应仍报错，不伪装成无字图片
        with pytest.raises(attachments.AttachmentError, match="图片识别未完成"):
            await attachments.ingest(
                pool,
                brain.sealer,
                brain,
                "owner",
                "截断图片.png",
                _make_png_bytes(800, 600),
            )
        assert len(model.requests) == 4   # 截断那张确实重试过一次，没有落到剧本外的默认回复
    finally:
        await brain.nenrin.aclose()


@pytest.mark.asyncio(loop_scope="session")
async def test_context_images_order_cap_and_legacy_empty_sealed_compat(pool, clean, settings):
    # 6 页扫描 PDF 视觉识别 + 2 张独立图片 = 共 8 次视觉调用
    model = FakeLLM([f"第{i}页内容" for i in range(1, 7)] + ["图A", "图B"])
    brain, _ = await make_brain(pool, settings, model)
    try:
        pdf_att = await attachments.ingest(
            pool,
            brain.sealer,
            brain,
            "owner",
            "六页扫描单据.pdf",
            _make_blank_pdf_bytes(pages=6),
        )
        img_a = await attachments.ingest(
            pool,
            brain.sealer,
            brain,
            "owner",
            "正面.jpg",
            _make_png_bytes(640, 480, (40, 120, 220)),
        )
        img_b = await attachments.ingest(
            pool,
            brain.sealer,
            brain,
            "owner",
            "背面.jpg",
            _make_png_bytes(640, 480, (60, 180, 100)),
        )

        legacy_id = str(uuid.uuid4())
        async with pool.acquire() as conn:
            # 模拟 074 迁移前已存在的旧附件（images_sealed == ''）
            await conn.execute(
                "INSERT INTO chat_attachments(id, actor, name, extracted, method, chars, tokens, images_sealed) "
                "VALUES ($1::uuid, 'owner', $2, $3, '视觉识别', 10, 5, '')",
                legacy_id,
                brain.sealer.seal("历史旧图.png"),
                brain.sealer.seal("旧文字"),
            )

            # 单附件内最多封存 4 张压缩 JPEG
            pdf_sealed_raw = await conn.fetchval(
                "SELECT images_sealed FROM chat_attachments WHERE id = $1::uuid",
                pdf_att["id"],
            )
            pdf_decoded = json.loads(brain.sealer.open(pdf_sealed_raw))
            assert len(pdf_decoded) == 4

            # context_images 严格保持传入 ids 顺序、安全跳过旧记录、并严格遵守 max_images 上限
            ordered = await attachments.context_images(
                conn,
                brain.sealer,
                [img_b["id"], legacy_id, img_a["id"], pdf_att["id"]],
                max_images=4,
            )
            assert len(ordered) == 4
            assert [x["filename"] for x in ordered] == [
                "背面.jpg",
                "正面.jpg",
                "六页扫描单据.pdf",
                "六页扫描单据.pdf",
            ]
            assert [x["attachment_id"] for x in ordered] == [
                img_b["id"],
                img_a["id"],
                pdf_att["id"],
                pdf_att["id"],
            ]
    finally:
        await brain.nenrin.aclose()
