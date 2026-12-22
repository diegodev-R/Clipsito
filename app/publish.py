"""Publicacion en YouTube (API v3, resumable) y TikTok (Content Posting API)."""
from __future__ import annotations

from pathlib import Path

import httpx

GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
YOUTUBE_UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
TIKTOK_INIT_URL = "https://open.tiktokapis.com/v2/post/publish/video/init/"
CHUNK = 8 * 1024 * 1024


def youtube_access_token(st) -> str:
    if not (st.yt_client_id and st.yt_client_secret and st.yt_refresh_token):
        raise RuntimeError(
            "Falta configurar YouTube: client_id, client_secret y refresh_token "
            "en Ajustes → Publicar."
        )
    resp = httpx.post(
        GOOGLE_TOKEN_URL,
        data={
            "client_id": st.yt_client_id,
            "client_secret": st.yt_client_secret,
            "refresh_token": st.yt_refresh_token,
            "grant_type": "refresh_token",
        },
        timeout=30,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"No se pudo renovar el token de YouTube: {resp.text[:300]}")
    return resp.json()["access_token"]


def youtube_upload(path, title: str, description: str, st, privacy: str = "private",
                   progress=None, log=None) -> str:
    """Sube un MP4 y devuelve el videoId. Necesita credenciales OAuth propias."""
    path = Path(path)
    if not path.exists():
        raise RuntimeError(f"No existe el archivo: {path}")

    token = youtube_access_token(st)
    size = path.stat().st_size
    metadata = {
        "snippet": {"title": title[:100] or path.stem, "description": description[:4900]},
        "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False},
    }
    headers = {
        "Authorization": f"Bearer {token}",
        "X-Upload-Content-Length": str(size),
        "X-Upload-Content-Type": "video/mp4",
        "Content-Type": "application/json; charset=UTF-8",
    }
    init = httpx.post(
        f"{YOUTUBE_UPLOAD_URL}?uploadType=resumable&part=snippet,status",
        headers=headers,
        json=metadata,
        timeout=60,
    )
    if init.status_code not in (200, 201):
        raise RuntimeError(f"YouTube rechazo la subida: {init.text[:400]}")
    upload_url = init.headers["location"]
    if log:
        log(f"YouTube: subiendo {path.name} ({size / 1_048_576:.1f} MB)")

    offset = 0
    video_id = ""
    with open(path, "rb") as fh:
        while offset < size:
            chunk = fh.read(CHUNK)
            end = offset + len(chunk) - 1
            resp = httpx.put(
                upload_url,
                headers={
                    "Content-Length": str(len(chunk)),
                    "Content-Range": f"bytes {offset}-{end}/{size}",
                },
                content=chunk,
                timeout=300,
            )
            if resp.status_code not in (200, 201, 308):
                raise RuntimeError(f"Fallo subiendo a YouTube: {resp.text[:400]}")
            offset = end + 1
            if progress:
                progress(int(offset / size * 100), "Subiendo a YouTube…")
            if resp.status_code in (200, 201):
                video_id = (resp.json() or {}).get("id", "")
    if log:
        log(f"YouTube OK: https://youtu.be/{video_id}" if video_id else "YouTube: subida terminada")
    return video_id


def tiktok_upload(path, title: str, st, progress=None, log=None) -> str:
    """Publica con la Content Posting API. Requiere app aprobada y token de usuario."""
    path = Path(path)
    if not st.tiktok_access_token:
        raise RuntimeError(
            "Falta el token de TikTok. Necesitas una app aprobada en "
            "developers.tiktok.com con el scope video.publish y pegar el access_token "
            "en Ajustes → Publicar."
        )
    size = path.stat().st_size
    if size > 64 * 1024 * 1024:
        raise RuntimeError("TikTok solo acepta subidas directas de hasta 64 MB.")

    init = httpx.post(
        TIKTOK_INIT_URL,
        headers={
            "Authorization": f"Bearer {st.tiktok_access_token}",
            "Content-Type": "application/json; charset=UTF-8",
        },
        json={
            "post_info": {"title": title[:2200], "privacy_level": "SELF_ONLY"},
            "source_info": {
                "source": "FILE_UPLOAD",
                "video_size": size,
                "chunk_size": size,
                "total_chunk_count": 1,
            },
        },
        timeout=60,
    )
    data = init.json() if init.content else {}
    if init.status_code != 200 or data.get("error", {}).get("code") not in (None, "ok"):
        raise RuntimeError(f"TikTok rechazo la publicacion: {init.text[:400]}")

    upload_url = data["data"]["upload_url"]
    publish_id = data["data"]["publish_id"]
    with open(path, "rb") as fh:
        put = httpx.put(
            upload_url,
            headers={
                "Content-Type": "video/mp4",
                "Content-Range": f"bytes 0-{size - 1}/{size}",
                "Content-Length": str(size),
            },
            content=fh.read(),
            timeout=600,
        )
    if put.status_code not in (200, 201, 206):
        raise RuntimeError(f"Fallo subiendo a TikTok: {put.text[:400]}")
    if progress:
        progress(100, "Subido a TikTok (revision pendiente)")
    if log:
        log(f"TikTok publish_id={publish_id}")
    return publish_id
