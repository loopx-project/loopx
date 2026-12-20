"""Exact post image content survives preview, readback and multipart sizing."""
import json

import pytest

from loopx.extensions.lark.ts_bridge import (
    lark_markdown_post_content, lark_markdown_preview_matches, lark_markdown_readback_matches,
)
from loopx.extensions.lark.ts_bridge import post_request_bytes

TEXT = "**Image caption**\n\n```python\nprint('keep indentation')\n```"
KEYS = ("img_first", "img_second")


def test_exact_images_match_raw_post_and_real_cli_rendering():
    content = lark_markdown_post_content(TEXT, image_keys=KEYS)
    assert lark_markdown_preview_matches(text=TEXT, payload={"api": [{"body": {
        "msg_type": "post", "content": content}}]}, image_keys=KEYS)
    assert lark_markdown_readback_matches(text=TEXT, message={"msg_type": "post", "body": {"content": content}}, image_keys=KEYS)
    rendered = TEXT + "\n\n![Image](img_first)\n![Image](img_second)"
    assert lark_markdown_readback_matches(text=TEXT, message={"msg_type": "post", "content": rendered}, image_keys=KEYS)
    assert not lark_markdown_readback_matches(text=TEXT, message={"msg_type": "post", "content": rendered})


@pytest.mark.parametrize("changed", [(), ("img_first",), ("img_second", "img_first"),
    ("img_other", "img_second"), (*KEYS, "img_extra")])
def test_readback_rejects_missing_reordered_replaced_or_extra_images(changed):
    content = lark_markdown_post_content(TEXT, image_keys=changed)
    for actual in [{"body": {"content": content}},
                   {"content": TEXT + "\n" + "\n".join(f"![Image]({key})" for key in changed)}]:
        assert not lark_markdown_readback_matches(text=TEXT, message={"msg_type": "post", **actual}, image_keys=KEYS)


def test_hidden_image_node_fields_or_caption_lookalikes_cannot_verify():
    content = json.loads(lark_markdown_post_content(TEXT, image_keys=KEYS))
    content["zh_cn"]["content"][1][0]["extra"] = "changed"
    assert not lark_markdown_readback_matches(text=TEXT,
        message={"msg_type": "post", "body": {"content": content}}, image_keys=KEYS)
    assert not lark_markdown_readback_matches(text=TEXT,
        message={"msg_type": "text", "content": TEXT + "\n![Image](img_first)\n![Image](img_second)"}, image_keys=KEYS)


def test_multipart_envelope_budget_keeps_image_rows_for_mapping_and_string_templates():
    content = json.loads(lark_markdown_post_content(TEXT, image_keys=KEYS))
    plain = {"msg_type": "post", "content": lark_markdown_post_content(TEXT)}
    image = {"msg_type": "post", "content": json.dumps(content, ensure_ascii=False, separators=(",", ":"))}
    assert post_request_bytes(TEXT, image) > post_request_bytes(TEXT, plain)
    assert post_request_bytes(TEXT, {**image, "content": content}) == post_request_bytes(TEXT, image)


@pytest.mark.parametrize("separator", ["\u2028", "\u2029"])
def test_private_images_survive_unicode_lines_in_one_host_request(monkeypatch, separator):
    from loopx.extensions import ts_runtime
    from loopx.extensions.lark.private_delivery_discovery import private_answer_images

    calls = []
    invoke = ts_runtime.call_ts_extension_host

    def count(method, params, **kwargs):
        calls.append(params["exportName"])
        return invoke(method, params, **kwargs)

    monkeypatch.setattr(ts_runtime, "call_ts_extension_host", count)
    targets = [f"https://example.test/{i}.png" for i in range(32)]
    text = "图🪁" + separator + separator.join(f"![]({url})" for url in targets)
    body, images = private_answer_images(text)
    assert images == targets
    assert body == "图🪁" + separator + separator.join(f"[图片 {i}]({url})" for i, url in enumerate(targets, 1))
    assert private_answer_images(text, view="historical") == (text, targets)
    assert private_answer_images(text, view="progress") == (body, targets)
    assert private_answer_images("plain answer") == ("plain answer", [])
    assert calls == ["privateAnswerImages"] * 3
