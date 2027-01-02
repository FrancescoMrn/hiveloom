"""A Hiveloom project: several harnesses that live and deploy together.

A project is a folder inside an application repository (by convention
``hiveloom/``) that holds a small ``project.yaml`` and one folder per harness::

    hiveloom/
      project.yaml
      harnesses/
        invoice-normalizer/harness.yaml
        support-responder/harness.yaml

The folder name of a harness is its **slug**: the ``{slug}`` of
``/v1/harnesses/{slug}/...`` wherever the project is served. Everything that
takes a harness directory (``serve``, ``cloud``, ``package``) also takes a
project directory; :func:`resolve_target` is the one place that tells the two
apart.

Reading a project never imports harness code: ``project.yaml`` and the folder
names are enough to list what is there, and trust is decided per harness by
whoever loads one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from hiveloom.errors import SpecError
from hiveloom.spec.loader import HARNESS_FILENAME, atomic_write_text

PROJECT_FILENAME = "project.yaml"
#: What the project folder of an application repository is called.
CONVENTIONAL_ROOT = "hiveloom"
DEFAULT_HARNESSES_DIR = "./harnesses"

_SLUG_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?\Z")
_PROJECT_REF_RE = re.compile(r"prj_[a-z0-9]{6,60}\Z")
_BUCKET_URL_RE = re.compile(
    r"s3://[a-z0-9][a-z0-9.-]{1,61}[a-z0-9](/[A-Za-z0-9_!.'()=@:,+&~/-]*)?\Z"
)


def slugify(value: str, *, fallback: str = "harness") -> str:
    """The URL-safe slug for a harness or project name."""
    cleaned = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")[:64].strip("-")
    return cleaned or fallback


def check_slug(value: str) -> str:
    """``value`` when it can be a slug, else :class:`SpecError` naming one that can."""
    if not _SLUG_RE.match(value):
        raise SpecError(
            f"{value!r} cannot be a harness slug: use lowercase letters, digits and "
            f"dashes, 64 characters at most (for example {slugify(value)!r})"
        )
    return value


class ProjectCloudConfig(BaseModel):
    """The project on a linked server this folder deploys to. Unset until you link one."""

    model_config = ConfigDict(extra="forbid")

    url: str | None = Field(
        default=None, description="Origin of the linked server; written with project_ref."
    )
    project_ref: str | None = Field(
        default=None,
        description="The cloud project (prj_…); written by `hiveloom cloud link --project`.",
    )

    @field_validator("project_ref")
    @classmethod
    def _ref(cls, value: str | None) -> str | None:
        if value is not None and not _PROJECT_REF_RE.match(value):
            raise ValueError("project_ref must look like prj_ followed by letters and digits")
        return value


class ProjectServeConfig(BaseModel):
    """Defaults for ``hiveloom serve`` on this project."""

    model_config = ConfigDict(extra="forbid")

    port: int = Field(default=8080, ge=0, le=65535, description="Bind port.")
    cors_origins: list[str] = Field(
        default_factory=list,
        description="Browser origins allowed to call the API directly ('*' for any).",
    )


class ProjectRouterConfig(BaseModel):
    """The model that picks a harness for requests to the project address.

    Unset, it is the model most of the project's harnesses run on.
    """

    model_config = ConfigDict(extra="forbid")

    model: str | None = Field(default=None, description="Model id.")
    provider: str | None = Field(
        default=None, description="Its provider (default: claude). Needs `model`."
    )

    @model_validator(mode="after")
    def _together(self) -> ProjectRouterConfig:
        if self.provider is not None and self.model is None:
            raise ValueError("router.provider needs router.model")
        return self


class ProjectBucketConfig(BaseModel):
    """A folder of an S3 bucket whose files a request may name. No keys go here:
    the server signs in as the AWS identity its machine already has."""

    model_config = ConfigDict(extra="forbid")

    url: str = Field(description="s3://<bucket>, or s3://<bucket>/<folder> for a part of it.")
    region: str | None = Field(
        default=None, description="The bucket's AWS region (default: the environment's)."
    )
    endpoint_url: str | None = Field(
        default=None, description="Only for a store that speaks S3 but is not AWS."
    )

    @field_validator("url")
    @classmethod
    def _url(cls, value: str) -> str:
        folder = value.removeprefix("s3://").partition("/")[2].strip("/")
        parts = folder.split("/") if folder else []
        if not _BUCKET_URL_RE.match(value) or {"", ".", ".."} & set(parts):
            raise ValueError("url must look like s3://bucket or s3://bucket/folder")
        return value

    @property
    def bucket(self) -> str:
        return self.url.removeprefix("s3://").partition("/")[0]

    @property
    def prefix(self) -> str:
        """The folder with its closing slash, or ``""`` for the whole bucket."""
        folder = self.url.removeprefix("s3://").partition("/")[2].strip("/")
        return f"{folder}/" if folder else ""


class ProjectConfig(BaseModel):
    """The contents of ``project.yaml``."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = Field(default="1", description="project.yaml format version.")
    project: str = Field(description="Project slug.")
    description: str = Field(
        default="",
        max_length=2000,
        description="What the project is for, in a sentence or two. With it, a request to the "
        "project address that has no place here is refused instead of kept.",
    )
    harnesses_dir: str = Field(
        default=DEFAULT_HARNESSES_DIR, description="Folder holding one folder per harness."
    )
    cloud: ProjectCloudConfig = Field(default_factory=ProjectCloudConfig)
    serve: ProjectServeConfig = Field(default_factory=ProjectServeConfig)
    router: ProjectRouterConfig = Field(default_factory=ProjectRouterConfig)
    buckets: dict[str, ProjectBucketConfig] = Field(
        default_factory=dict,
        description="S3 folders to read files from, by the name a request uses: "
        "bucket://<name>/<path>.",
    )

    @field_validator("schema_version", mode="before")
    @classmethod
    def _version(cls, value: Any) -> str:
        if str(value) != "1":
            raise ValueError(f"unsupported project.yaml schema_version {value!r}; expected '1'")
        return "1"

    @field_validator("buckets")
    @classmethod
    def _names(cls, value: dict[str, ProjectBucketConfig]) -> dict[str, ProjectBucketConfig]:
        for name in value:
            if not _SLUG_RE.match(name):
                raise ValueError(
                    f"a bucket's name is lowercase letters, digits and dashes, got {name!r}"
                )
        return value

    @field_validator("project")
    @classmethod
    def _slug(cls, value: str) -> str:
        if not _SLUG_RE.match(value):
            raise ValueError(
                f"project must be a slug (lowercase letters, digits, dashes), got {value!r}"
            )
        return value


@dataclass(frozen=True)
class Project:
    """A loaded project folder."""

    root: Path
    config: ProjectConfig

    @property
    def path(self) -> Path:
        return self.root / PROJECT_FILENAME

    @property
    def harnesses_dir(self) -> Path:
        folder = (self.root / self.config.harnesses_dir).resolve()
        if folder != self.root and self.root not in folder.parents:
            raise SpecError(
                f"harnesses_dir {self.config.harnesses_dir!r} must stay inside {self.root}"
            )
        return folder

    def harnesses(self) -> dict[str, Path]:
        """``{slug: directory}`` for every folder that holds a ``harness.yaml``."""
        folder = self.harnesses_dir
        if not folder.is_dir():
            return {}
        found: dict[str, Path] = {}
        for child in sorted(folder.iterdir()):
            if child.is_dir() and (child / HARNESS_FILENAME).is_file():
                found[check_slug(child.name)] = child.resolve()
        return found

    @property
    def state_dir(self) -> Path:
        """What ``serve`` and ``ask`` keep for the project itself (requests, shared
        files and data), unless they are given a ``--state-dir``."""
        return self.root / ".hiveloom" / "serve"

    def harness_dir(self, slug: str) -> Path:
        """Where the harness ``slug`` lives, existing or not."""
        return self.harnesses_dir / check_slug(slug)


@dataclass(frozen=True)
class Target:
    """What a path given to ``serve``, ``cloud`` or ``package`` turned out to be."""

    #: The loaded project, or ``None`` for a single harness directory.
    project: Project | None
    harnesses: dict[str, Path] = field(default_factory=dict)

    @property
    def single(self) -> bool:
        return self.project is None


def _project_file(path: str | Path) -> Path | None:
    """``project.yaml`` in ``path``, or in the ``hiveloom/`` folder of an
    application repository when ``path`` is that repository's root."""
    candidate = Path(path)
    if candidate.name == PROJECT_FILENAME:
        return candidate if candidate.is_file() else None
    if (candidate / PROJECT_FILENAME).is_file():
        return candidate / PROJECT_FILENAME
    nested = candidate / CONVENTIONAL_ROOT / PROJECT_FILENAME
    return nested if nested.is_file() and not (candidate / HARNESS_FILENAME).exists() else None


def is_project(path: str | Path) -> bool:
    """Whether ``path`` is a project folder (or its ``project.yaml``)."""
    return _project_file(path) is not None


def load_project(path: str | Path) -> Project:
    """Load ``project.yaml`` from a project folder. Imports no harness code."""
    file = _project_file(path)
    if file is None:
        raise SpecError(
            f"no {PROJECT_FILENAME} in {path}; create one with "
            "`hiveloom init <folder> --project <name>`"
        )
    try:
        raw = yaml.safe_load(file.read_text(encoding="utf-8"))
    except (yaml.YAMLError, UnicodeDecodeError) as exc:
        raise SpecError(f"{file} is not valid YAML: {exc}") from exc
    if not isinstance(raw, dict):
        raise SpecError(f"{file} must be a YAML mapping")
    try:
        config = ProjectConfig.model_validate(raw)
    except ValidationError as exc:
        details = "; ".join(
            f"{'.'.join(str(part) for part in error['loc']) or 'project.yaml'}: {error['msg']}"
            for error in exc.errors()
        )
        raise SpecError(f"invalid {file}: {details}") from exc
    return Project(root=file.parent.resolve(), config=config)


def find_project(start: str | Path) -> Project | None:
    """The project that owns ``start``: itself, or the nearest folder above it
    whose ``harnesses_dir`` contains it."""
    current = Path(start).resolve()
    for folder in (current, *current.parents):
        if not (folder / PROJECT_FILENAME).is_file():
            continue
        project = load_project(folder)
        if folder == current or project.harnesses_dir in current.parents:
            return project
        return None
    return None


def init_project(directory: str | Path, name: str, description: str = "") -> Project:
    """Create ``project.yaml`` and the harnesses folder. Refuses an existing project."""
    root = Path(directory)
    if (root / PROJECT_FILENAME).exists():
        raise SpecError(f"a project already exists at {root / PROJECT_FILENAME}")
    if (root / HARNESS_FILENAME).exists():
        raise SpecError(
            f"{root} is itself a harness; a project is the folder around one "
            "(for example hiveloom/ with hiveloom/harnesses/<slug>/)"
        )
    try:
        config = ProjectConfig(
            project=slugify(name, fallback="project"), description=description.strip()
        )
    except ValidationError as exc:
        raise SpecError(f"invalid project: {exc.errors()[0]['msg']}") from exc
    root.mkdir(parents=True, exist_ok=True)
    (root / config.harnesses_dir).mkdir(parents=True, exist_ok=True)
    atomic_write_text(root / PROJECT_FILENAME, dump_project(config))
    return load_project(root)


def ensure_project_for(harness_dir: str | Path) -> Project | None:
    """The project a new harness belongs to, created when the path asks for one.

    A path written as ``hiveloom/harnesses/<slug>`` asks for the project layout,
    so a missing ``hiveloom/project.yaml`` is created, named after the folder
    around it. Any other path outside a project is a harness on its own.
    """
    target = Path(harness_dir).resolve()
    existing = find_project(target)
    if existing is not None:
        check_slug(target.name)
        return existing
    layout = (CONVENTIONAL_ROOT, Path(DEFAULT_HARNESSES_DIR).name)
    if Path(harness_dir).parts[-3:-1] != layout:
        return None
    check_slug(target.name)
    root = target.parent.parent
    return init_project(root, root.parent.name)


def dump_project(config: ProjectConfig) -> str:
    """``project.yaml`` text for ``config``."""
    data = config.model_dump(mode="json")
    for block in ("cloud", "router"):  # a project needs neither
        data[block] = {key: value for key, value in data[block].items() if value is not None}
        if not data[block]:
            data.pop(block)
    for block in ("description", "buckets"):
        if not data[block]:
            data.pop(block)
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True)


def set_cloud_ref(project: Project, *, url: str, project_ref: str) -> Project:
    """Record the linked cloud project in ``project.yaml``.

    ``project.yaml`` is a hand-edited, committed file, so its comments and
    layout are kept: only the two ``cloud`` keys change. If the file is laid
    out in a way that cannot be edited line by line, it is rewritten whole.
    """
    wanted = project.config.model_copy(
        update={"cloud": ProjectCloudConfig(url=url, project_ref=project_ref)}
    )
    original = project.path.read_text(encoding="utf-8")
    edited = _edit_cloud_block(original, {"url": url, "project_ref": project_ref})
    try:
        clean = ProjectConfig.model_validate(yaml.safe_load(edited)) == wanted
    except (yaml.YAMLError, ValidationError):
        clean = False
    atomic_write_text(project.path, edited if clean else dump_project(wanted))
    return load_project(project.root)


def _edit_cloud_block(text: str, values: dict[str, str]) -> str:
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines) if re.match(r"cloud:\s*(#.*)?$", line)), None)
    if start is None:
        block = ["cloud:", *(f"  {key}: {value}" for key, value in values.items())]
        return "\n".join([*lines, *block]) + "\n"
    end = start + 1
    while end < len(lines) and (not lines[end].strip() or lines[end][0] in " #"):
        end += 1
    block = lines[start + 1 : end]
    for key, value in values.items():
        for index, line in enumerate(block):
            match = re.match(rf"(\s+){key}:\s*[^#]*?(\s+#.*)?$", line)
            if match:
                block[index] = f"{match[1]}{key}: {value}{match[2] or ''}"
                break
        else:
            last = max((i for i, line in enumerate(block) if line.strip()), default=-1)
            block.insert(last + 1, f"  {key}: {value}")
    return "\n".join([*lines[: start + 1], *block, *lines[end:]]) + "\n"


def resolve_target(path: str | Path) -> Target:
    """Tell a project directory from a harness directory.

    A single harness is keyed by the slug of its folder's name; callers that
    know the spec may rename it. Nothing here loads a spec.
    """
    if is_project(path):
        project = load_project(path)
        return Target(project=project, harnesses=project.harnesses())
    candidate = Path(path)
    file = candidate if candidate.name == HARNESS_FILENAME else candidate / HARNESS_FILENAME
    if not file.is_file():
        raise SpecError(
            f"{path} is neither a harness (no {HARNESS_FILENAME}) nor a project "
            f"(no {PROJECT_FILENAME})"
        )
    base = file.parent.resolve()
    return Target(project=None, harnesses={slugify(base.name): base})
