"""全站共享角色库与场景道具库 + 自由画布解耦验收测试（Phase 1）。"""
from __future__ import annotations

import io

from sqlalchemy import inspect

from app.api.v2 import free_canvas as free_canvas_module
from tests.test_free_canvas_core import _headers, client


def _upload_dummy_png(headers: dict[str, str], name: str = "sample.png", color: tuple[int, int, int] = (20, 40, 80)) -> int:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (8, 8), color=color).save(buf, format="PNG")
    resp = client.post(
        "/api/v1/resources?media_type=image&direction=input",
        files={"file": (name, io.BytesIO(buf.getvalue()), "image/png")},
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    return int(resp.json()["id"])


def test_global_asset_tables_exist() -> None:
    from app.db import engine

    inspector = inspect(engine)
    for tbl in ("global_assets", "global_asset_variants", "global_asset_versions"):
        assert inspector.has_table(tbl), tbl


def test_free_canvas_decoupled_from_short_drama_flag(monkey_patch_canvas_enabled: None) -> None:
    orig = free_canvas_module.settings.short_drama_enabled
    free_canvas_module.settings.short_drama_enabled = False
    try:
        resp = client.get("/api/v2/free-canvas/ensure-project", headers=_headers())
        assert resp.status_code == 200, resp.text
        assert resp.json()["id"] > 0
    finally:
        free_canvas_module.settings.short_drama_enabled = orig


def test_global_asset_crud_variants_versions_and_sharing() -> None:
    admin_hdr = _headers()
    rid1 = _upload_dummy_png(admin_hdr, "char_v1.png", (10, 20, 30))
    rid2 = _upload_dummy_png(admin_hdr, "char_v2.png", (100, 120, 140))
    private_rid = _upload_dummy_png(admin_hdr, "private_only.png", (200, 50, 50))

    # 1. 创建角色与场景、道具
    r_char = client.post(
        "/api/v2/global-assets",
        json={
            "kind": "character",
            "name": "林疏",
            "aliases": ["女主", "小疏"],
            "tags": ["现代都市", "主角"],
            "prompt_snippet": "black bob hair, trench coat, calm amber eyes",
            "negative_prompt": "extra fingers",
            "primary_resource_id": rid1,
            "reference_resource_ids": [rid2],
        },
        headers=admin_hdr,
    )
    assert r_char.status_code == 201, r_char.text
    char = r_char.json()
    assert char["version"] == 1
    assert char["primary_resource_id"] == rid1
    assert len(char["versions"]) == 1

    r_scene = client.post(
        "/api/v2/global-assets",
        json={"kind": "scene", "name": "霓虹雨夜巷口", "tags": ["赛博"]},
        headers=admin_hdr,
    )
    assert r_scene.status_code == 201
    r_prop = client.post(
        "/api/v2/global-assets",
        json={"kind": "prop", "name": "青铜钥匙", "tags": ["悬疑"]},
        headers=admin_hdr,
    )
    assert r_prop.status_code == 201

    # 2. 按分类/关键字/标签查询
    list_sp = client.get("/api/v2/global-assets?kind=scene_prop", headers=admin_hdr).json()
    sp_names = {i["name"] for i in list_sp["items"]}
    assert "霓虹雨夜巷口" in sp_names and "青铜钥匙" in sp_names and "林疏" not in sp_names

    list_q = client.get("/api/v2/global-assets?q=小疏", headers=admin_hdr).json()
    assert [i["id"] for i in list_q["items"]] == [char["id"]]

    # 3. 添加造型变体 + 换主图版本升级 + summary-batch
    r_var = client.post(
        f"/api/v2/global-assets/{char['id']}/variants",
        json={"name": "战损状态", "prompt_snippet": "torn coat, subtle bruise", "primary_resource_id": rid2},
        headers=admin_hdr,
    )
    assert r_var.status_code == 201, r_var.text
    var = r_var.json()

    r_patch = client.patch(
        f"/api/v2/global-assets/{char['id']}",
        json={"primary_resource_id": rid2},
        headers=admin_hdr,
    )
    assert r_patch.status_code == 200
    assert r_patch.json()["version"] == 2
    assert len(r_patch.json()["versions"]) == 3  # initial + variant_initial + manual_adopt

    batch = client.get(f"/api/v2/global-assets/summary-batch?ids={char['id']}", headers=admin_hdr).json()
    entry = batch["items"][str(char["id"])]
    assert entry["version"] == 2
    assert entry["primary_resource_id"] == rid2
    assert entry["variants"][str(var["id"])]["primary_resource_id"] == rid2

    # 4. 切换回第一版主图 -> 版本号继续递增到 3
    first_ver_id = next(v["id"] for v in r_patch.json()["versions"] if v["resource_id"] == rid1 and v["variant_id"] is None)
    r_adopt = client.post(
        f"/api/v2/global-assets/{char['id']}/versions/{first_ver_id}/adopt",
        headers=admin_hdr,
    )
    assert r_adopt.status_code == 200
    assert r_adopt.json()["version"] == 3
    assert r_adopt.json()["primary_resource_id"] == rid1

    # 5. 多账号全站共享 & 共享资源读取校验
    u_resp = client.post(
        "/api/v1/users",
        json={"username": "creator_b", "password": "password123", "role": "user"},
        headers=admin_hdr,
    )
    assert u_resp.status_code == 201, u_resp.text
    token_b = client.post("/api/v1/auth/login", json={"username": "creator_b", "password": "password123"}).json()["access_token"]
    b_hdr = {"Authorization": f"Bearer {token_b}"}

    assert client.get(f"/api/v2/global-assets/{char['id']}", headers=b_hdr).status_code == 200
    assert client.get(f"/api/v1/resources/{rid1}", headers=b_hdr).status_code == 200
    assert client.get(f"/api/v1/resources/{rid1}/file", headers=b_hdr).status_code == 200
    # 未加入共享资产库的私有素材依然返回 404
    assert client.get(f"/api/v1/resources/{private_rid}", headers=b_hdr).status_code == 404

    # creator_b 也可以直接编辑该共享资产
    r_edit_b = client.patch(
        f"/api/v2/global-assets/{char['id']}",
        json={"tags": ["现代都市", "女主", "协作修改"]},
        headers=b_hdr,
    )
    assert r_edit_b.status_code == 200
    assert "协作修改" in r_edit_b.json()["tags"]

    # 6. 画布反向入库 from-resource
    r_cap = client.post(
        "/api/v2/global-assets/from-resource",
        json={
            "resource_id": private_rid,
            "mode": "add_variant",
            "target_asset_id": char["id"],
            "variant_name": "晚礼服",
            "prompt_snippet": "evening gown",
        },
        headers=admin_hdr,
    )
    assert r_cap.status_code == 201, r_cap.text
    assert any(v["name"] == "晚礼服" and v["primary_resource_id"] == private_rid for v in r_cap.json()["variants"])

    # 7. 删除后再查询 summary-batch 应标记 deleted=True
    del_resp = client.delete(f"/api/v2/global-assets/{r_prop.json()['id']}", headers=b_hdr)
    assert del_resp.status_code == 204
    del_batch = client.get(f"/api/v2/global-assets/summary-batch?ids={r_prop.json()['id']}", headers=admin_hdr).json()
    assert del_batch["items"][str(r_prop.json()["id"])]["deleted"] is True


def test_phase2_templates_and_legacy_drama_migration() -> None:
    from app.db import SessionLocal
    from app.models import Character, CharacterVariant, Location, Prop, ShortDramaProject, User

    admin_hdr = _headers()
    rid_char = _upload_dummy_png(admin_hdr, "legacy_char.png", (40, 80, 120))
    rid_var = _upload_dummy_png(admin_hdr, "legacy_var.png", (60, 120, 160))
    rid_loc = _upload_dummy_png(admin_hdr, "legacy_loc.png", (90, 140, 60))
    rid_prop = _upload_dummy_png(admin_hdr, "legacy_prop.png", (180, 120, 40))

    # 1. 提示词模板读写（普通账号也应可读写）
    t_get = client.get("/api/v2/global-assets/templates", headers=admin_hdr)
    assert t_get.status_code == 200
    assert "character_turnaround" in t_get.json()
    t_put = client.put(
        "/api/v2/global-assets/templates",
        json={"scene_concept": "影视空镜：{{名称}} - {{描述}}"},
        headers=admin_hdr,
    )
    assert t_put.status_code == 200
    assert t_put.json()["scene_concept"] == "影视空镜：{{名称}} - {{描述}}"

    # 2. 写入历史短剧资产记录
    db = SessionLocal()
    try:
        admin = db.query(User).filter(User.username == "admin").first()
        assert admin is not None
        proj = ShortDramaProject(owner_id=admin.id, name="旧山海短剧")
        db.add(proj)
        db.flush()
        ch = Character(
            owner_id=admin.id,
            project_id=proj.id,
            name="沈离",
            aliases=["阿离"],
            appearance="白衣长发少年",
            negative_traits=["现代服饰"],
            primary_resource_id=rid_char,
        )
        db.add(ch)
        db.flush()
        db.add(
            CharacterVariant(
                owner_id=admin.id,
                character_id=ch.id,
                name="黑甲战装",
                wardrobe="玄铁战袍",
                primary_resource_id=rid_var,
            )
        )
        loc = Location(
            owner_id=admin.id,
            project_id=proj.id,
            name="昆仑雪巅",
            description="雪峰云海",
            lighting="冷冽晨光",
            primary_resource_id=rid_loc,
        )
        db.add(loc)
        prop = Prop(
            owner_id=admin.id,
            project_id=proj.id,
            name="碧落剑",
            description="古风长剑",
            resource_id=rid_prop,
        )
        db.add(prop)
        db.commit()
        cid, lid, pid = ch.id, loc.id, prop.id
    finally:
        db.close()

    # 3. 预览 + 一键迁入 + 幂等去重
    preview1 = client.get("/api/v2/global-assets/legacy-drama-preview", headers=admin_hdr).json()
    match_proj = next(p for p in preview1["projects"] if p["project_name"] == "旧山海短剧")
    assert match_proj["characters"][0]["already_imported"] is False
    assert match_proj["characters"][0]["variant_count"] == 1

    imp1 = client.post(
        "/api/v2/global-assets/import-legacy-drama",
        json={"character_ids": [cid], "location_ids": [lid], "prop_ids": [pid]},
        headers=admin_hdr,
    )
    assert imp1.status_code == 200, imp1.text
    body = imp1.json()
    assert body["imported_count"] == 3
    assert body["skipped_count"] == 0
    imported_char = next(i for i in body["items"] if i["kind"] == "character")
    assert imported_char["name"] == "沈离"
    assert len(imported_char["variants"]) == 1
    assert imported_char["variants"][0]["name"] == "黑甲战装"

    # 再次预览应全部标记已迁入，重复导入自动跳过
    preview2 = client.get("/api/v2/global-assets/legacy-drama-preview", headers=admin_hdr).json()
    match_proj2 = next(p for p in preview2["projects"] if p["project_name"] == "旧山海短剧")
    assert match_proj2["characters"][0]["already_imported"] is True
    assert match_proj2["locations"][0]["already_imported"] is True
    assert match_proj2["props"][0]["already_imported"] is True

    imp2 = client.post(
        "/api/v2/global-assets/import-legacy-drama",
        json={"character_ids": [cid], "location_ids": [lid], "prop_ids": [pid]},
        headers=admin_hdr,
    )
    assert imp2.status_code == 200
    assert imp2.json()["imported_count"] == 0
    assert imp2.json()["skipped_count"] == 3


def test_phase3_iris_global_asset_tools() -> None:
    from app.assistant.tools import registry
    from app.db import SessionLocal
    from app.models import User

    l0_names = set(registry.tool_names_for_role("user", "l0"))
    l1_names = set(registry.tool_names_for_role("user", "l1"))
    assert {"list_global_assets", "get_global_asset"} <= l0_names
    assert {"upsert_global_asset", "canvas_place_global_assets"} <= l1_names

    admin_hdr = _headers()
    rid = _upload_dummy_png(admin_hdr, "iris_char.png", (120, 40, 200))

    db = SessionLocal()
    try:
        user = db.query(User).filter(User.username == "admin").first()
        assert user is not None

        # 1. Iris 创建全局角色（附带变体）
        r1 = registry.dispatch(
            db,
            user,
            "upsert_global_asset",
            {
                "kind": "character",
                "name": "陆星辰",
                "tags": ["科幻", "主角"],
                "prompt_snippet": "silver short hair, cyber visor",
                "primary_resource_id": rid,
                "variant_name": "宇航服",
                "variant_prompt": "white space suit",
            },
        )
        assert r1["ok"] is True, r1
        aid = r1["data"]["id"]

        # 2. Iris 检索并读取详情
        r2 = registry.dispatch(db, user, "list_global_assets", {"kind": "character", "q": "陆星辰"})
        assert r2["ok"] is True
        assert any(it["id"] == aid for it in r2["data"]["items"])

        r3 = registry.dispatch(db, user, "get_global_asset", {"asset_id": aid})
        assert r3["ok"] is True
        variant_id = r3["data"]["variants"][0]["id"]

        # 3. Iris 投放到画布并生成 canvas_op
        r4 = registry.dispatch(
            db,
            user,
            "canvas_place_global_assets",
            {
                "asset_items": [{"asset_id": aid, "variant_id": variant_id}],
                "target_generator_node_id": 77,
                "inject_prompt": True,
            },
        )
        assert r4["ok"] is True, r4
        cop = r4["canvas_op"]
        assert cop["op"] == "place_global_assets"
        assert cop["target_generator_node_id"] == 77
        assert cop["inject_prompt"] is True
        assert cop["items"][0]["resource_id"] == rid
        assert "white space suit" in cop["items"][0]["prompt_snippet"]
    finally:
        db.close()
