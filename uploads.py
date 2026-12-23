"""제보에 붙이는 스크린샷과 동영상의 규칙. 파일 이름이 아니라 내용의 첫 부분을 보고 형식을 판단한다."""
MB = 1024 * 1024
MAX_FILES = 5
MAX_SIZE = {"image": 10 * MB, "video": 200 * MB}
EXT = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "video/mp4": "mp4", "video/webm": "webm"}
HEAD = 64  # 형식을 알아내는 데 필요한 첫 바이트 수
# MP4와 상자 구조는 같지만 브라우저가 못 여는 형식(아이폰 MOV, HEIC 사진 등)
NOT_MP4 = {b"qt  ", b"heic", b"heix", b"hevc", b"mif1", b"msf1", b"avif", b"avis", b"M4A "}


class UploadError(ValueError):
    pass


def kind_of(head: bytes) -> str:
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head[4:8] == b"ftyp" and head[8:12] not in NOT_MP4:
        return "video/mp4"
    if head.startswith(b"\x1a\x45\xdf\xa3") and b"webm" in head:
        return "video/webm"
    raise UploadError("PNG, JPG, WebP, MP4, WebM 파일만 첨부할 수 있습니다")


def check_size(mime: str, size: int) -> None:
    limit = MAX_SIZE[mime.split("/")[0]]
    if size > limit:
        raise UploadError(f"{'이미지는' if mime.startswith('image') else '동영상은'} {limit // MB}MB까지 첨부할 수 있습니다")


def clean_name(name: str) -> str:
    """화면에 보여 줄 이름. 저장할 때는 쓰지 않으므로 경로를 벗어날 수 없다."""
    name = "".join(c for c in name.replace("\\", "/").split("/")[-1] if c.isprintable()).strip()
    return name[-100:] or "이름 없는 파일"
