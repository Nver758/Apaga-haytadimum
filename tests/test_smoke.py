from conftest import open_intake, start_and_fill, submit


def test_happy_path(app, db, worker):
    intake = open_intake(app, db)
    c = app.test_client()
    tok, app_id = start_and_fill(app, c, db, intake, "student1@example.test")
    r = submit(c, tok, app_id)
    assert r.status_code == 200, r.data
    assert r.json["number"].startswith("APAGA-2027-")
    n = worker.drain()
    assert n >= 3
    rows = db.q("SELECT channel, status, last_error FROM outbox")
    print([tuple(r) for r in rows])
    assert all(r["status"] == "done" for r in rows)


def test_all_pages_render(app, db, worker):
    from conftest import staff_login
    intake = open_intake(app, db)
    c = app.test_client()
    tok, app_id = start_and_fill(app, c, db, intake, "student2@example.test")
    submit(c, tok, app_id)
    worker.drain()
    for p in ["/", "/eligibility", "/specialties", "/terms", "/me", f"/me/applications/{app_id}", "/apply"]:
        r = c.get(p, follow_redirects=True)
        assert r.status_code == 200, (p, r.status_code)
    s = app.test_client()
    staff_login(s)
    fv = db.val("SELECT current_form_version_id FROM intakes WHERE id=?", (intake["id"],))
    sid = db.val("SELECT id FROM specialties LIMIT 1")
    for p in ["/admin/", "/admin/applications", f"/admin/applications/{app_id}", "/admin/intakes", f"/admin/intakes/{intake['id']}",
              "/admin/specialties", f"/admin/specialties/{sid}", f"/admin/forms/{fv}", f"/admin/forms/{fv}/preview", "/admin/exports",
              "/admin/integrations", "/admin/content", "/admin/content?edit=privacy", "/admin/stats", "/admin/users", "/admin/retention",
              "/admin/audit", "/admin/profile", f"/admin/exports/{intake['id']}/csv", f"/admin/exports/{intake['id']}/download",
              "/admin/exports/all/download", "/admin/applications?gpa_scale=20&sort=gpa"]:
        r = s.get(p)
        assert r.status_code == 200, (p, r.status_code, r.get_data(as_text=True)[:300])
