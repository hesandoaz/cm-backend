from __future__ import annotations

from io import BytesIO


DEMO_TENANT_ID = "tnt_demo_001"


def tenant_lookup(client, email: str) -> dict:
    response = client.post("/api/v1/auth/lookup", json={"email": email})
    assert response.status_code == 200
    return response.json()


def login(
    client,
    email: str = "admin@cm-ai.local",
    password: str = "Admin123!",
    tenant_id: str | None = None,
) -> dict[str, str]:
    resolved_tenant_id = tenant_id
    if resolved_tenant_id is None and email != "superadmin@cm-ai.local":
        lookup = tenant_lookup(client, email)
        assert lookup["is_superadmin"] is False
        resolved_tenant_id = lookup["tenant_id"]
        assert resolved_tenant_id

    request_headers = {}
    if resolved_tenant_id:
        request_headers["X-Tenant-ID"] = resolved_tenant_id

    response = client.post(
        "/api/v1/auth/login",
        headers=request_headers,
        json={"email": email, "password": password},
    )
    assert response.status_code == 200
    access_token = response.json()["access_token"]

    auth_headers = {"Authorization": f"Bearer {access_token}"}
    if resolved_tenant_id:
        auth_headers["X-Tenant-ID"] = resolved_tenant_id
    return auth_headers


def worker_headers(tenant_id: str = DEMO_TENANT_ID) -> dict[str, str]:
    return {
        "X-Worker-Token": "test-worker-token",
        "X-Tenant-ID": tenant_id,
    }


def test_superadmin_login_and_me_without_tenant_header(client):
    headers = login(client, email="superadmin@cm-ai.local", password="SuperAdmin123!")

    me_response = client.get("/api/v1/auth/me", headers=headers)

    assert me_response.status_code == 200
    payload = me_response.json()
    assert payload["email"] == "superadmin@cm-ai.local"
    assert payload["role"] == "superadmin"
    assert payload["tenant_id"] is None


def test_tenant_lookup_login_and_me(client):
    lookup_response = tenant_lookup(client, "admin@cm-ai.local")

    assert lookup_response == {
        "is_superadmin": False,
        "tenant_id": DEMO_TENANT_ID,
    }

    headers = login(client)
    me_response = client.get("/api/v1/auth/me", headers=headers)

    assert me_response.status_code == 200
    payload = me_response.json()
    assert payload["email"] == "admin@cm-ai.local"
    assert payload["role"] == "admin"
    assert payload["tenant_id"] == DEMO_TENANT_ID
    assert payload["projects"] == []


def test_refresh_rotates_access_token_for_tenant_user(client):
    login_response = client.post(
        "/api/v1/auth/login",
        headers={"X-Tenant-ID": DEMO_TENANT_ID},
        json={"email": "admin@cm-ai.local", "password": "Admin123!"},
    )
    assert login_response.status_code == 200

    refresh_response = client.post("/api/v1/auth/refresh")

    assert refresh_response.status_code == 200
    assert refresh_response.json()["access_token"]
    assert refresh_response.cookies.get("cm_ai_refresh_token")


def test_tenant_scoped_routes_require_valid_tenant_context(client):
    superadmin_headers = login(client, email="superadmin@cm-ai.local", password="SuperAdmin123!")
    tenant_headers = login(client)

    missing_tenant_response = client.get(
        "/api/v1/projects/prj_001/folders",
        headers={"Authorization": tenant_headers["Authorization"]},
    )
    assert missing_tenant_response.status_code == 400
    assert missing_tenant_response.json()["detail"] == "X-Tenant-ID header is required"

    unknown_tenant_response = client.get(
        "/api/v1/projects/prj_001/folders",
        headers={
            "Authorization": tenant_headers["Authorization"],
            "X-Tenant-ID": "tnt_unknown_001",
        },
    )
    assert unknown_tenant_response.status_code == 404

    deactivate_response = client.patch(
        f"/api/v1/superadmin/tenants/{DEMO_TENANT_ID}",
        headers=superadmin_headers,
        json={"status": "inactive"},
    )
    assert deactivate_response.status_code == 200

    inactive_tenant_response = client.get("/api/v1/projects/prj_001/folders", headers=tenant_headers)
    assert inactive_tenant_response.status_code == 403
    assert inactive_tenant_response.json()["detail"] == "Tenant is inactive"


def test_invitation_lifecycle_and_listing(client):
    headers = login(client)

    create_response = client.post(
        "/api/v1/auth/invitations",
        headers=headers,
        json={
            "email": "new.user@cm-ai.local",
            "role": "viewer",
            "project_ids": ["prj_001"],
        },
    )
    assert create_response.status_code == 200
    invitation_url = create_response.json()["invitation_url"]
    token = invitation_url.split("?", maxsplit=1)[0].rstrip("/").split("/")[-1]

    list_response = client.get("/api/v1/auth/invitations", headers=headers)
    assert list_response.status_code == 200
    invitations = list_response.json()["invitations"]
    assert invitations[0]["email"] == "new.user@cm-ai.local"
    assert invitations[0]["status"] == "pending"

    accept_response = client.post(
        f"/api/v1/auth/invitations/{token}/accept?tenant_id={DEMO_TENANT_ID}",
        headers={"X-Tenant-ID": DEMO_TENANT_ID},
        json={"name": "New User", "password": "Password123!"},
    )
    assert accept_response.status_code == 200

    list_after_accept = client.get("/api/v1/auth/invitations", headers=headers)
    assert list_after_accept.status_code == 200
    assert list_after_accept.json()["invitations"][0]["status"] == "accepted"


def test_user_crud_flow(client):
    headers = login(client)

    create_response = client.post(
        "/api/v1/auth/users",
        headers=headers,
        json={
            "name": "Field Viewer",
            "email": "viewer@cm-ai.local",
            "role": "viewer",
            "password": "Viewer123!",
            "is_active": True,
        },
    )
    assert create_response.status_code == 201
    created_user = create_response.json()

    get_response = client.get(f"/api/v1/auth/users/{created_user['id']}", headers=headers)
    assert get_response.status_code == 200
    assert get_response.json()["email"] == "viewer@cm-ai.local"

    update_response = client.patch(
        f"/api/v1/auth/users/{created_user['id']}",
        headers=headers,
        json={
            "role": "contractor",
            "is_active": False,
        },
    )
    assert update_response.status_code == 200
    assert update_response.json()["role"] == "contractor"
    assert update_response.json()["is_active"] is False

    delete_response = client.delete(f"/api/v1/auth/users/{created_user['id']}", headers=headers)
    assert delete_response.status_code == 204

    get_deleted_response = client.get(f"/api/v1/auth/users/{created_user['id']}", headers=headers)
    assert get_deleted_response.status_code == 404


def test_superadmin_tenant_user_email_update_refreshes_lookup(client):
    superadmin_headers = login(client, email="superadmin@cm-ai.local", password="SuperAdmin123!")

    create_response = client.post(
        f"/api/v1/superadmin/tenants/{DEMO_TENANT_ID}/users",
        headers=superadmin_headers,
        json={
            "name": "Tenant Viewer",
            "email": "tenant.viewer@cm-ai.local",
            "password": "Viewer123!",
            "role": "viewer",
        },
    )
    assert create_response.status_code == 201
    user_id = create_response.json()["id"]

    update_response = client.patch(
        f"/api/v1/superadmin/tenants/{DEMO_TENANT_ID}/users/{user_id}",
        headers=superadmin_headers,
        json={"email": "tenant.viewer.updated@cm-ai.local"},
    )
    assert update_response.status_code == 200
    assert update_response.json()["email"] == "tenant.viewer.updated@cm-ai.local"

    old_lookup = tenant_lookup(client, "tenant.viewer@cm-ai.local")
    assert old_lookup["tenant_id"] is None

    new_lookup = tenant_lookup(client, "tenant.viewer.updated@cm-ai.local")
    assert new_lookup["tenant_id"] == DEMO_TENANT_ID

    updated_user_headers = login(
        client,
        email="tenant.viewer.updated@cm-ai.local",
        password="Viewer123!",
    )
    me_response = client.get("/api/v1/auth/me", headers=updated_user_headers)
    assert me_response.status_code == 200
    assert me_response.json()["email"] == "tenant.viewer.updated@cm-ai.local"


def test_project_isolation_for_non_admin(client):
    headers = login(client, email="engineer@cm-ai.local", password="Engineer123!")

    allowed_response = client.get("/api/v1/projects/prj_001/access-check", headers=headers)
    denied_response = client.get("/api/v1/projects/prj_002/access-check", headers=headers)

    assert allowed_response.status_code == 200
    assert denied_response.status_code == 403
    assert denied_response.json()["detail"] == "Project access denied"


def test_project_folder_structure_is_seeded(client):
    headers = login(client)

    response = client.get("/api/v1/projects/prj_001/folders", headers=headers)

    assert response.status_code == 200
    folders = response.json()["folders"]
    assert len(folders) == 3
    assert folders[0]["name"] == "Admin"
    assert folders[-1]["name"] == "Design"


def test_project_document_registry_flow(client):
    headers = login(client)

    folders_response = client.get("/api/v1/projects/prj_001/folders", headers=headers)
    assert folders_response.status_code == 200
    folder_id = folders_response.json()["folders"][0]["id"]

    create_response = client.post(
        "/api/v1/projects/prj_001/documents",
        headers=headers,
        json={
            "folder_id": folder_id,
            "title": "Quality Checklist",
            "file_name": "quality-checklist.pdf",
        },
    )
    assert create_response.status_code == 201
    assert create_response.json()["title"] == "Quality Checklist"
    assert create_response.json()["status"] == "draft"

    list_response = client.get("/api/v1/projects/prj_001/documents", headers=headers)
    assert list_response.status_code == 200
    documents = list_response.json()["documents"]
    assert len(documents) == 1
    assert documents[0]["file_name"] == "quality-checklist.pdf"

    filtered_response = client.get(
        f"/api/v1/projects/prj_001/documents?folder_id={folder_id}&status=draft",
        headers=headers,
    )
    assert filtered_response.status_code == 200
    assert len(filtered_response.json()["documents"]) == 1


def test_project_document_upload_flow(client, monkeypatch):
    from app.services.storage_service import storage_service

    monkeypatch.setattr(
        storage_service,
        "upload_bytes",
        lambda **kwargs: f"projects/{kwargs['project_id']}/{kwargs['folder_path']}/{kwargs['file_name']}",
    )

    headers = login(client)
    folders_response = client.get("/api/v1/projects/prj_001/folders", headers=headers)
    folder_id = folders_response.json()["folders"][0]["id"]

    upload_response = client.post(
        "/api/v1/projects/prj_001/documents/upload",
        headers=headers,
        files={"file": ("daily-log.pdf", BytesIO(b"pdf-content"), "application/pdf")},
        data={
            "folder_id": folder_id,
            "title": "Daily Log",
        },
    )

    assert upload_response.status_code == 201
    payload = upload_response.json()
    assert payload["status"] == "uploaded"
    assert payload["storage_key"].endswith("daily-log.pdf")
    assert payload["content_type"] == "application/pdf"

    monkeypatch.setattr(
        storage_service,
        "generate_presigned_get_url",
        lambda **kwargs: f"https://signed.example/{kwargs['content_disposition']}/{kwargs['object_key']}",
    )

    access_response = client.get(
        f"/api/v1/projects/prj_001/documents/{payload['id']}/access",
        headers=headers,
    )
    assert access_response.status_code == 200
    assert access_response.json()["download_url"].startswith("https://signed.example/attachment/")
    assert access_response.json()["preview_url"].startswith("https://signed.example/inline/")

    status_response = client.patch(
        f"/api/v1/projects/prj_001/documents/{payload['id']}/status",
        headers=headers,
        json={"status": "indexed"},
    )
    assert status_response.status_code == 200
    indexed_payload = status_response.json()
    assert indexed_payload["status"] == "indexed"
    assert indexed_payload["extracted_page_count"] >= 1
    assert indexed_payload["detected_language"] == "en"
    assert "Extracted summary placeholder" in indexed_payload["extraction_preview"]
    assert indexed_payload["last_processed_at"] is not None


def test_admin_can_create_project_and_seed_folders(client):
    headers = login(client)

    create_response = client.post(
        "/api/v1/projects",
        headers=headers,
        json={
            "name": "North Tower",
            "member_user_ids": ["usr_admin_001"],
            "folders": [
                {"name": "Admin", "path": "admin", "sort_order": 10},
                {"name": "Submittals", "path": "submittals", "sort_order": 20},
            ],
        },
    )

    assert create_response.status_code == 201
    created = create_response.json()
    assert created["name"] == "North Tower"
    assert created["id"].startswith("prj_north-tower_")

    folders_response = client.get(f"/api/v1/projects/{created['id']}/folders", headers=headers)
    assert folders_response.status_code == 200
    folders = folders_response.json()["folders"]
    assert len(folders) == 2
    assert folders[0]["path"] == "admin"
    management_response = client.get(f"/api/v1/projects/{created['id']}/management", headers=headers)
    assert management_response.status_code == 200
    assert management_response.json()["member_user_ids"] == ["usr_admin_001"]
    assert len(management_response.json()["folders"]) == 2


def test_admin_can_update_and_delete_project(client):
    headers = login(client)

    create_response = client.post(
        "/api/v1/projects",
        headers=headers,
        json={
            "name": "South Tower",
            "member_user_ids": ["usr_admin_001"],
            "folders": [
                {"name": "Admin", "path": "admin", "sort_order": 10},
            ],
        },
    )
    project_id = create_response.json()["id"]

    update_response = client.patch(
        f"/api/v1/projects/{project_id}",
        headers=headers,
        json={
            "name": "South Tower Renovation",
            "member_user_ids": ["usr_admin_001", "usr_eng_001"],
            "folders": [
                {"name": "Admin", "path": "admin", "sort_order": 10},
                {"name": "Reports", "path": "reports", "sort_order": 20},
            ],
        },
    )
    assert update_response.status_code == 200
    updated = update_response.json()
    assert updated["name"] == "South Tower Renovation"
    assert updated["member_user_ids"] == ["usr_admin_001", "usr_eng_001"]
    assert len(updated["folders"]) == 2

    engineer_headers = login(client, email="engineer@cm-ai.local", password="Engineer123!")
    access_response = client.get(f"/api/v1/projects/{project_id}/access-check", headers=engineer_headers)
    assert access_response.status_code == 200

    delete_response = client.delete(f"/api/v1/projects/{project_id}", headers=headers)
    assert delete_response.status_code == 204

    get_deleted_response = client.get(f"/api/v1/projects/{project_id}/management", headers=headers)
    assert get_deleted_response.status_code == 404


def test_admin_cannot_delete_folder_with_documents(client):
    headers = login(client)

    create_response = client.post(
        "/api/v1/projects",
        headers=headers,
        json={
            "name": "Folder Guard Project",
            "member_user_ids": ["usr_admin_001"],
            "folders": [
                {"name": "Admin", "path": "admin", "sort_order": 10},
                {"name": "Reports", "path": "reports", "sort_order": 20},
            ],
        },
    )
    assert create_response.status_code == 201
    project_id = create_response.json()["id"]

    folders_response = client.get(f"/api/v1/projects/{project_id}/folders", headers=headers)
    folders = folders_response.json()["folders"]
    admin_folder_id = folders[0]["id"]

    document_response = client.post(
        f"/api/v1/projects/{project_id}/documents",
        headers=headers,
        json={
            "folder_id": admin_folder_id,
            "title": "Folder Bound Document",
            "file_name": "folder-bound.pdf",
        },
    )
    assert document_response.status_code == 201

    update_response = client.patch(
        f"/api/v1/projects/{project_id}",
        headers=headers,
        json={
            "name": "Folder Guard Project",
            "member_user_ids": ["usr_admin_001"],
            "folders": [
                {"id": folders[1]["id"], "name": "Reports", "path": "reports", "sort_order": 20},
            ],
        },
    )
    assert update_response.status_code == 400
    assert "Cannot delete folders that contain documents" in update_response.json()["detail"]


def test_worker_can_list_fetch_access_and_update_documents(client, monkeypatch):
    from app.services.storage_service import storage_service

    admin_headers = login(client)
    folders_response = client.get("/api/v1/projects/prj_001/folders", headers=admin_headers)
    folder_id = folders_response.json()["folders"][0]["id"]

    monkeypatch.setattr(
        storage_service,
        "upload_bytes",
        lambda **kwargs: f"projects/{kwargs['project_id']}/{kwargs['folder_path']}/{kwargs['file_name']}",
    )
    monkeypatch.setattr(
        storage_service,
        "generate_presigned_get_url",
        lambda **kwargs: f"https://signed.example/{kwargs['content_disposition']}/{kwargs['object_key']}",
    )

    upload_response = client.post(
        "/api/v1/projects/prj_001/documents/upload",
        headers=admin_headers,
        files={"file": ("handoff.pdf", BytesIO(b"worker-content"), "application/pdf")},
        data={
            "folder_id": folder_id,
            "title": "Worker Handoff",
        },
    )
    assert upload_response.status_code == 201
    document_id = upload_response.json()["id"]

    queue_response = client.get("/api/v1/worker/documents", headers=worker_headers())
    assert queue_response.status_code == 200
    queued_documents = queue_response.json()["documents"]
    assert any(document["id"] == document_id for document in queued_documents)

    claim_response = client.post(
        "/api/v1/worker/documents/claim",
        headers=worker_headers(),
        json={"status": "uploaded"},
    )
    assert claim_response.status_code == 200
    claimed_payload = claim_response.json()
    assert claimed_payload["claimed"] is True
    assert claimed_payload["document"]["id"] == document_id
    assert claimed_payload["document"]["worker_claimed_by"] == "ai-worker"
    assert claimed_payload["document"]["worker_lease_expires_at"] is not None

    queue_after_claim = client.get("/api/v1/worker/documents", headers=worker_headers())
    assert queue_after_claim.status_code == 200
    assert all(document["id"] != document_id for document in queue_after_claim.json()["documents"])

    detail_response = client.get(f"/api/v1/worker/documents/{document_id}", headers=worker_headers())
    assert detail_response.status_code == 200
    assert detail_response.json()["title"] == "Worker Handoff"

    access_response = client.get(f"/api/v1/worker/documents/{document_id}/access", headers=worker_headers())
    assert access_response.status_code == 200
    assert access_response.json()["download_url"].startswith("https://signed.example/attachment/")

    status_response = client.patch(
        f"/api/v1/worker/documents/{document_id}/status",
        headers=worker_headers(),
        json={"status": "parsing"},
    )
    assert status_response.status_code == 200
    assert status_response.json()["status"] == "parsing"
    assert status_response.json()["worker_claimed_by"] is None

    unauthorized_response = client.get("/api/v1/worker/documents")
    assert unauthorized_response.status_code == 400
