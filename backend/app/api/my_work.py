"""Read-only POS task discovery for linked staff. Destination checks remain authoritative."""

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session

from app.api import after_hours, reception_breakfast
from app.api.deps import get_current_user
from app.db.database import get_db

router = APIRouter()


def same_operator(request: Request, response: Response, user=Depends(get_current_user)):
    """Reject a stale tab if another employee has taken over this browser."""
    response.headers["Cache-Control"] = "private, no-store"
    if request.url.path.endswith("/after-hours/settings"):
        # Independent owner settings use their existing permission and revision controls.
        return user
    expected = f"{user.id}.{user.session_version or 1}"
    if request.headers.get("X-POS-Operator") != expected:
        raise HTTPException(409, "Account changed. Reopen My POS tasks before continuing.")
    return user


@router.get("/my-work")
def my_work(db: Session = Depends(get_db), user=Depends(same_operator)):
    tasks = []
    if user.role != "staff" or not user.is_active or user.must_change_password:
        return {"tasks": tasks}
    # Do not call Accounting, open a register, or fetch order/guest data here.
    # Check both scopes separately. One unavailable station must not hide the other.
    for key, resolve in (("breakfast", reception_breakfast.scope), ("sales", after_hours.sale_scope)):
        try:
            resolve(db, user)
        except HTTPException as exc:
            if exc.status_code == 403:
                continue
            if exc.status_code not in (409, 503):
                raise
            status = "check_shift" if exc.status_code == 409 else "unavailable"
        else:
            status = "ready"
        tasks.append({"key": key, "status": status})
    return {"tasks": tasks}
