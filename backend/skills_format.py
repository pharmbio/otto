from pathlib import Path


#: The repository root (backend/ sits directly under it).
REPO_ROOT = Path(__file__).resolve().parents[1]
SKILLS_DIR = REPO_ROOT / "skills"


def _get_skill_path(skill_name: str) -> Path:
    skill_dir = SKILLS_DIR / skill_name
    candidates = (
        skill_dir / "SKILL.md",
        skill_dir / f"{skill_name}.md",
    )

    for candidate in candidates:
        if candidate.exists():
            return candidate

    return candidates[0]


def _parse_frontmatter(markdown_text: str) -> dict[str, str]:
    lines = markdown_text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}

    metadata: dict[str, str] = {}
    for line in lines[1:]:
        stripped = line.strip()
        if stripped == "---":
            break
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        metadata[key.strip()] = value.strip()
    return metadata


def read_skill_metadata(skill_name: str) -> dict[str, str]:
    """Extract frontmatter metadata from a skill markdown file."""
    skill_path = _get_skill_path(skill_name)
    try:
        metadata = _parse_frontmatter(skill_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {
            "skill_name": skill_name,
            "name": skill_name,
            "description": f"Error: Skill {skill_name} does not exist.",
        }

    return {
        "skill_name": skill_name,
        "name": metadata.get("name", skill_name),
        "description": metadata.get("description", "No description provided."),
    }


def _repo_relative(path: Path) -> str:
    """``skills/<name>/SKILL.md`` — the form read_file accepts from the repo root."""
    try:
        return path.relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return str(path)


def format_skill_summaries(skill_names: list[str]) -> str:
    """Render skill names, SKILL.md paths and descriptions for prompt injection.

    The path is part of the entry so an agent opens the skill on the first try
    instead of guessing where skills live.
    """
    lines = []
    for skill_name in skill_names:
        metadata = read_skill_metadata(skill_name)
        location = _repo_relative(_get_skill_path(skill_name))
        lines.append(f'- `{metadata["skill_name"]}` (read `{location}`): {metadata["description"]}')
    return "\n".join(lines)

