"""Original file and thumbnail serving routes."""

from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse

from ekko import config
from ekko.search import query
from ekko.web.deps import get_db

IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}

router = APIRouter()


@router.get("/file/{shot_id}")
def get_file(shot_id: int, conn=Depends(get_db)):
    """Serve the original file with content type and disposition per kind."""
    row = conn.execute(
        f"SELECT s.path, s.kind FROM shots s WHERE s.id = ? AND {query.SERVABLE}",
        (shot_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Not Found")

    file_path = config.resolve_original(row["path"])
    if file_path is None:
        raise HTTPException(status_code=404, detail="Not Found")

    headers = {"Cache-Control": "private, max-age=86400"}
    row_kind = row["kind"]
    if row_kind == "pdf":
        media_type = "application/pdf"
        headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(file_path.name)}"
    elif row_kind == "text":
        media_type = "text/plain; charset=utf-8"
    else:
        media_type = IMAGE_TYPES.get(file_path.suffix.lower(), "application/octet-stream")

    return FileResponse(file_path, media_type=media_type, headers=headers)


@router.get("/thumb/{shot_id}")
def get_thumb(shot_id: int, conn=Depends(get_db)):
    """Serve the generated webp thumbnail."""
    row = conn.execute(
        f"SELECT s.kind FROM shots s WHERE s.id = ? AND {query.SERVABLE}",
        (shot_id,),
    ).fetchone()
    thumb_path = config.INDEX / "thumbs" / f"{shot_id}.webp"
    if row is None or row["kind"] != "image" or not thumb_path.is_file():
        raise HTTPException(status_code=404, detail="Not Found")

    return FileResponse(thumb_path, headers={"Cache-Control": "private, max-age=86400"})
