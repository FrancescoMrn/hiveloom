"""Files that stay in the owner's own S3 bucket.

A project connects a folder of a bucket under a name (``buckets`` in
``project.yaml``). A request then names a file of it where it would name an
uploaded one, ``bucket://<name>/<path>``. The server copies the file into the
run's private working directory just before the run and deletes it with that
directory. The run itself gets no credentials and no network.

The file is read with a signed request, never through a link: no address exists
that opens it. This module is given *access*, a function that turns a connection's
name and a path into the S3 client to read with. :func:`project_access` signs in as
whatever AWS identity the process has.
"""

from __future__ import annotations

import contextlib
import hashlib
import re
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from hiveloom.errors import SpecError
from hiveloom.serve.errors import ApiError

if TYPE_CHECKING:  # pragma: no cover - typing only
    from hiveloom.harness.project import ProjectBucketConfig

SCHEME = "bucket://"
#: As large as an uploaded file may be.
MAX_FILE_BYTES = 50 * 1024 * 1024
#: Bucket files one request may name, so that a run's disk stays bounded.
MAX_FILES = 20
_DOWNLOAD_SECONDS = 120
_CHUNK = 1024 * 1024
_ADDRESS = re.compile(r"([a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?)/(.+)\Z", re.DOTALL)


class StoredFile(NamedTuple):
    """One object, and a client that may read it."""

    client: Any
    bucket: str
    key: str


#: ``(connection name, path) -> StoredFile``. Raises :class:`ApiError`.
Access = Callable[[str, str], StoredFile]


def is_address(file_id: str) -> bool:
    return file_id.startswith(SCHEME)


def parse(address: str) -> tuple[str, str]:
    """``(name, path)`` of ``bucket://<name>/<path>``. The path is taken as
    written, and can never leave the connected folder."""
    match = _ADDRESS.match(address.removeprefix(SCHEME))
    if not is_address(address) or match is None:
        raise ApiError(
            400, "invalid_file_ids", f"{address!r} is not {SCHEME}<name>/<path of a file>"
        )
    name, path = match[1], match[2]
    if (
        path.endswith("/")
        or any(part in ("", ".", "..") for part in path.split("/"))
        or not path.isprintable()
        or len(path.encode()) > 1024
    ):
        raise ApiError(400, "invalid_file_ids", f"{path!r} is not the path of a file in a bucket")
    return name, path


def short_id(address: str) -> str:
    """Tells two files of one name apart in a working directory."""
    return hashlib.sha256(address.encode()).hexdigest()[:8]


def download(found: StoredFile, target: Path, *, what: str) -> dict[str, Any]:
    """Copy an object to ``target`` and say which version of it that was.
    ``what`` names it in errors."""
    from botocore import exceptions as aws

    deadline = time.monotonic() + _DOWNLOAD_SECONDS
    digest, size = hashlib.sha256(), 0
    try:
        answer = found.client.get_object(Bucket=found.bucket, Key=found.key)
        with contextlib.closing(answer["Body"]) as body, target.open("wb") as out:
            while chunk := body.read(_CHUNK):
                size += len(chunk)
                if size > MAX_FILE_BYTES:
                    raise ApiError(413, "too_large", f"{what} is over {MAX_FILE_BYTES} bytes")
                if time.monotonic() > deadline:
                    raise TimeoutError
                digest.update(chunk)
                out.write(chunk)
    except aws.ClientError as exc:
        target.unlink(missing_ok=True)
        raise _refused(what, exc) from None
    except (aws.HTTPClientError, aws.ConnectionError, OSError) as exc:
        target.unlink(missing_ok=True)
        raise ApiError(
            500, "bucket_unavailable", f"{what} could not be read: {type(exc).__name__}"
        ) from None
    except aws.BotoCoreError as exc:  # no identity, say, or no region
        target.unlink(missing_ok=True)
        raise ApiError(500, "bucket_unavailable", f"{what} could not be read: {exc}") from None
    except ApiError:
        target.unlink(missing_ok=True)
        raise
    return {
        "bytes": size,
        "sha256": digest.hexdigest(),
        "etag": str(answer.get("ETag") or "").strip('"') or None,
        "version_id": answer.get("VersionId"),
    }


def _refused(what: str, exc: Any) -> ApiError:
    status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    said = str(exc.response.get("Error", {}).get("Code") or f"HTTP {status}")[:64]
    if exc.operation_name != "GetObject":  # the identity was refused, before any file
        return ApiError(500, "bucket_unavailable", f"{what}: AWS refused our identity ({said})")
    if status == 404:
        return ApiError(404, "file_not_found", f"{what} does not exist ({said})")
    if status == 403:
        # S3 says the same for a missing file unless the role may list the bucket.
        return ApiError(
            404,
            "file_not_found",
            f"{what} does not exist, or its bucket does not let us read it ({said})",
        )
    return ApiError(500, "bucket_unavailable", f"{what} could not be read ({said})")


def s3_client(
    bucket: str,
    *,
    region: str | None = None,
    endpoint_url: str | None = None,
    credentials: Mapping[str, str] | None = None,
) -> Any:
    """A client to read ``bucket`` with. ``credentials`` are the temporary ones of a
    role (``access_key_id``, ``secret_access_key``, ``session_token``); without them
    it signs in as whoever AWS says this process is."""
    import botocore.config
    import botocore.session

    # In the host name, a bucket's name takes us to its own region at once. A name
    # with dots breaks the certificate there, and another store may not have such
    # host names.
    virtual = endpoint_url is None and "." not in bucket
    keys = credentials or {}
    return botocore.session.get_session().create_client(
        "s3",
        region_name=region,
        endpoint_url=endpoint_url,
        aws_access_key_id=keys.get("access_key_id"),
        aws_secret_access_key=keys.get("secret_access_key"),
        aws_session_token=keys.get("session_token"),
        config=botocore.config.Config(
            signature_version="s3v4",
            connect_timeout=5,
            read_timeout=15,
            retries={"total_max_attempts": 2},
            s3={"addressing_style": "virtual" if virtual else "path"},
        ),
    )


def project_access(buckets: Mapping[str, ProjectBucketConfig]) -> Access | None:
    """Access to the buckets of a ``project.yaml``, as whoever AWS says this process
    is: a role of its machine, container or CI job (workload identity), an
    ``aws sso login``, or keys in the environment. ``None`` when the project
    connects none."""
    if not buckets:
        return None
    try:
        from botocore.exceptions import BotoCoreError
    except ImportError as exc:
        raise SpecError(
            "project.yaml connects a bucket, which needs the s3 extra: pip install 'hiveloom[s3]'"
        ) from exc

    clients: dict[str, Any] = {}

    def access(name: str, path: str) -> StoredFile:
        bucket = buckets.get(name)
        if bucket is None:
            raise ApiError(
                404, "bucket_not_found", f"project.yaml connects no bucket named {name!r}"
            )
        if name not in clients:
            try:
                clients[name] = s3_client(
                    bucket.bucket, region=bucket.region, endpoint_url=bucket.endpoint_url
                )
            except BotoCoreError as exc:
                raise ApiError(
                    500, "bucket_unavailable", f"no access to the bucket {name!r}: {exc}"
                ) from exc
        return StoredFile(clients[name], bucket.bucket, bucket.prefix + path)

    return access
