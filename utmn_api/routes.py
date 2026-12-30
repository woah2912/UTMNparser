from fastapi import APIRouter, Depends, Response

from . import accounts, controllers

router = APIRouter(prefix="/api/v1")
router.get("/health", tags=["Система"])(controllers.health)
auth = APIRouter(prefix="/auth", tags=["Вход"])
auth.get("/session")(accounts.status)
auth.post("/setup", status_code=201)(accounts.setup)
auth.post("/login")(accounts.login)
auth.post("/logout", status_code=204)(accounts.logout)
auth.post("/password")(accounts.change_password)
router.include_router(auth)

admin = APIRouter(prefix="/admin", tags=["Пользователи"])
admin.get("/users")(accounts.list_users)
admin.post("/users", status_code=201)(accounts.create_user)
admin.patch("/users/{user_id}")(accounts.edit_user)
router.include_router(admin)

staff = APIRouter(dependencies=[Depends(accounts.require_user)])
staff.get("/catalog", tags=["Справочники"])(controllers.metadata)
staff.post("/objects", status_code=201, tags=["Справочники"])(controllers.add_object)
staff.get("/articles/{article_id}", tags=["Публикации"])(controllers.article)
staff.post("/reports", tags=["Отчёт"])(controllers.report)
archive = APIRouter(prefix="/reports/archive", tags=["Архив отчётов"])
archive.post("", status_code=201)(controllers.save_report)
archive.get("")(controllers.history)
archive.get("/{report_id}")(controllers.saved_report)
archive.delete("/{report_id}", status_code=204)(controllers.delete_report)
archive.get("/{report_id}/articles")(controllers.saved_articles)
archive.get("/{report_id}/docx", response_class=Response,
            responses={200: {"content": {controllers.DOCX: {"schema": {"type": "string", "format": "binary"}}}}}
            )(controllers.saved_export)
staff.include_router(archive)
staff.post(
    "/reports/docx", tags=["Отчёт"], response_class=Response,
    responses={200: {"content": {
        controllers.DOCX: {"schema": {"type": "string", "format": "binary"}}
    }}},
)(controllers.export)
router.include_router(staff)
