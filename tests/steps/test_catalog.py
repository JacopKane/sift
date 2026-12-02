"""Steps for tests/features/catalog.feature."""

from __future__ import annotations

from pathlib import Path

from pytest_bdd import given, parsers, scenarios, then

from sift.models import Candidate, ScanNode, Verdict
from sift.plan import build_plan
from sift.survey import candidates_for_model
from tests.machine import KB, Machine
from tests.steps.conftest import all_nodes, node_at, tree_of

scenarios("catalog.feature")


@given(parsers.parse('a folder "{relpath}" holding {size:d} KB'))
def a_folder_holding(machine: Machine, relpath: str, size: int) -> None:
    target = machine.path(relpath) / "contents.bin"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"\0" * (size * KB))


@given(parsers.parse('a file "{relpath}" of {size:d} KB'))
def a_file_of(machine: Machine, relpath: str, size: int) -> None:
    target = machine.path(relpath)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"\0" * (size * KB))


def _node(reports: list[ScanNode], machine: Machine, relpath: str) -> ScanNode:
    node = node_at(tree_of(reports), machine.path(relpath))
    assert node is not None, f"{relpath} was not surveyed"
    return node


def _candidates(reports: list[ScanNode]) -> list[Candidate]:
    return candidates_for_model(tree_of(reports))


def _candidate(reports: list[ScanNode], machine: Machine, relpath: str) -> Candidate:
    wanted = machine.path(relpath)
    found = next((c for c in _candidates(reports) if c.path == wanted), None)
    assert found is not None, f"{relpath} was not offered to the model"
    return found


# ------------------------------------------------------- catalog verdicts ----


@then(parsers.parse('"{relpath}" is regenerable'))
def is_regenerable(reports: list[ScanNode], machine: Machine, relpath: str) -> None:
    assert _node(reports, machine, relpath).verdict is Verdict.REGENERABLE


@then(parsers.parse('"{relpath}" is irreplaceable'))
def is_irreplaceable(reports: list[ScanNode], machine: Machine, relpath: str) -> None:
    assert _node(reports, machine, relpath).verdict is Verdict.IRREPLACEABLE


@then(parsers.parse('"{relpath}" can be restored with "{command}"'))
def can_be_restored_with(
    reports: list[ScanNode], machine: Machine, relpath: str, command: str
) -> None:
    assert _node(reports, machine, relpath).restore == command


@then(parsers.parse('"{relpath}" is not recognised'))
def is_not_recognised(reports: list[ScanNode], machine: Machine, relpath: str) -> None:
    assert _node(reports, machine, relpath).verdict is None


@then(parsers.parse('"{relpath}" is never proposed for deletion'))
def never_proposed(reports: list[ScanNode], machine: Machine, relpath: str) -> None:
    assert _node(reports, machine, relpath).verdict is Verdict.IRREPLACEABLE
    assert machine.path(relpath) not in {c.path for c in _candidates(reports)}


@then(parsers.parse('"{relpath}" reports its full size'))
def reports_full_size(reports: list[ScanNode], machine: Machine, relpath: str) -> None:
    node = _node(reports, machine, relpath)
    on_disk = sum(
        path.stat().st_size for path in machine.path(relpath).rglob("*") if path.is_file()
    )
    assert on_disk > 0, "the fixture directory should contain something"
    assert node.size_bytes == on_disk


@then(parsers.parse('nothing inside "{relpath}" was explored'))
def nothing_inside_explored(reports: list[ScanNode], machine: Machine, relpath: str) -> None:
    settled = machine.path(relpath)
    assert not _node(reports, machine, relpath).children, (
        "a directory the catalog already named needs its total, not its contents"
    )
    inside = [node for node in reports if settled in node.path.parents]
    assert not inside, f"{len(inside)} nodes were built inside an already-settled directory"


# ------------------------------------------------ what reaches the model ----


@then(parsers.parse('"{relpath}" is a candidate'))
def is_a_candidate(reports: list[ScanNode], machine: Machine, relpath: str) -> None:
    _candidate(reports, machine, relpath)


@then(parsers.parse('"{relpath}" is not a candidate'))
def is_not_a_candidate(reports: list[ScanNode], machine: Machine, relpath: str) -> None:
    assert machine.path(relpath) not in {c.path for c in _candidates(reports)}


@then("no candidate was recognised by the catalog")
def no_candidate_was_recognised(reports: list[ScanNode], machine: Machine) -> None:
    tree = tree_of(reports)
    for candidate in _candidates(reports):
        node = node_at(tree, candidate.path)
        assert node is not None
        assert node.verdict is None, f"{candidate.path} was already settled by the catalog"


@then("candidates are offered largest first")
def candidates_largest_first(reports: list[ScanNode]) -> None:
    sizes = [c.size_bytes for c in _candidates(reports)]
    assert sizes == sorted(sizes, reverse=True)


@then("no candidate counts bytes another candidate already counted")
def candidates_are_disjoint(reports: list[ScanNode]) -> None:
    # A big file and the directory it sits in can both be candidates — that is the
    # point — but between them they must add up to no more than what is there.
    candidates = _candidates(reports)
    assert sum(c.size_bytes for c in candidates) <= tree_of(reports).size_bytes


@then(parsers.parse('the candidate "{relpath}" leaves out "{name}"'))
def candidate_leaves_out(
    reports: list[ScanNode], machine: Machine, relpath: str, name: str
) -> None:
    candidate = _candidate(reports, machine, relpath)
    assert name not in {file.name for file in candidate.largest_files}
    broken_out = _node(reports, machine, f"{relpath}/{name}")
    assert candidate.size_bytes < broken_out.size_bytes, (
        "the remainder should be what is left after the big file, not the whole directory"
    )


@then(parsers.parse("the model is asked about fewer than {limit:d} directories"))
def asked_about_fewer_than(reports: list[ScanNode], limit: int) -> None:
    assert len(_candidates(reports)) < limit


@then(parsers.parse('the candidate "{relpath}" reports its largest files'))
def candidate_reports_largest_files(
    reports: list[ScanNode], machine: Machine, relpath: str
) -> None:
    candidate = _candidate(reports, machine, relpath)
    assert candidate.largest_files, "a candidate with files should name some of them"
    sizes = [f.size_bytes for f in candidate.largest_files]
    assert sizes == sorted(sizes, reverse=True)


@then(parsers.parse('the candidate "{relpath}" reports which extensions fill it'))
def candidate_reports_extensions(reports: list[ScanNode], machine: Machine, relpath: str) -> None:
    candidate = _candidate(reports, machine, relpath)
    assert ".dmg" in candidate.extensions
    assert ".pdf" in candidate.extensions


# ------------------------------------------------------- tools by name ----

VERDICT_ON_THE_PAGE = {
    "rebuilds itself": Verdict.REGENERABLE,
    "needs a decision": Verdict.REVIEW,
}

# Each cache with what lies beside it and is no cache, such as settings a person wrote
# or installed commands. A rule that is one folder too wide would take those along.
FILES_OF_TOOL: dict[str, tuple[str, ...]] = {
    "pnpm": (
        "Library/pnpm/store/v11/files/00/ab12cd",
        "Library/pnpm/store/v3/files/00/ef34ab",
        "Library/pnpm/global/v11/5f1c/package.json",
    ),
    "Gradle": (
        ".gradle/caches/modules-2/files-2.1/org.jetbrains/annotations/annotations.jar",
        ".gradle/gradle.properties",
        ".gradle/init.d/company.init.gradle.kts",
    ),
    "Go": (
        "go/pkg/mod/golang.org/x/mod@v0.20.0/modfile/read.go",
        "go/pkg/mod/cache/download/golang.org/x/mod/@v/v0.20.0.zip",
        "go/bin/gopls",
        "go/src/notes/main.go",
    ),
    "Next.js": (
        "Sites/client-app/next.config.js",
        "Sites/client-app/.next/server/app/page.js",
        "Sites/shop/next.config.mjs",
        "Sites/shop/.next/server/app/page.js",
        "Sites/blog/next.config.ts",
        "Sites/blog/.next/server/app/page.js",
        "Sites/lab/next.config.mts",
        "Sites/lab/.next/server/app/page.js",
        "Sites/drafts/.next/chapter-two.md",
    ),
    "Hugging Face": (
        ".cache/huggingface/hub/models--bert/blobs/403450e2",
        ".cache/huggingface/token",
        ".cache/another-tool/state.db",
    ),
    "Ollama": (
        ".ollama/models/blobs/sha256-11aa",
        ".ollama/models/manifests/registry.ollama.ai/library/my-own/latest",
        ".ollama/id_ed25519",
    ),
    "conda": (
        "miniconda3/conda-meta/history",
        "miniconda3/pkgs/urls.txt",
        "miniconda3/pkgs/numpy-2.1.0/lib/numpy.so",
        "miniconda3/envs/science/conda-meta/history",
        "miniconda3/envs/science/lib/numpy.so",
        "Work/pkgs/handmade.txt",
    ),
    "iOS simulators": (
        "Library/Developer/CoreSimulator/Devices/5E1A/data/Containers/Data/notes.sqlite",
        "Library/Developer/CoreSimulator/Profiles/settings.plist",
    ),
}

SAME_ROW: dict[str, tuple[str, ...]] = {
    "Next.js": ("Sites/shop/.next", "Sites/blog/.next", "Sites/lab/.next"),
}


def _write(machine: Machine, *relpaths: str) -> None:
    for relpath in relpaths:
        target = machine.path(relpath)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(relpath.encode() * 100)


def _named_by(reports: list[ScanNode], machine: Machine, rule_id: str) -> set[str]:
    return {
        str(node.path.relative_to(machine.root))
        for node in all_nodes(tree_of(reports))
        if node.rule_id == rule_id
    }


@given(parsers.parse('a home with the files of {tool} in "{path}"'), target_fixture="expected_row")
def a_home_with_the_files_of(machine: Machine, tool: str, path: str) -> set[Path]:
    _write(machine, *FILES_OF_TOOL[tool])
    if tool == "Go":
        # Go leaves every unpacked module read-only.
        machine.path("go/pkg/mod/golang.org/x/mod@v0.20.0/modfile/read.go").chmod(0o444)
        machine.path("go/pkg/mod/golang.org/x/mod@v0.20.0/modfile").chmod(0o555)
    return {machine.path(relpath) for relpath in (path, *SAME_ROW.get(tool, ()))}


@then(parsers.parse('its row says "{verdict}", and the way back is "{way_back}"'))
def its_row_says(
    reports: list[ScanNode], expected_row: set[Path], verdict: str, way_back: str
) -> None:
    rows = [
        row
        for row in build_plan(tree_of(reports)).proposals
        if not expected_row.isdisjoint(row.paths)
    ]
    assert [set(row.paths) for row in rows] == [expected_row], (
        "one row should name exactly these folders, and nothing beside them"
    )
    assert rows[0].verdict is VERDICT_ON_THE_PAGE[verdict]
    assert rows[0].restore == way_back


@then("no model was asked")
def no_model_was_asked(reports: list[ScanNode], expected_row: set[Path]) -> None:
    # The model is only ever asked about candidates. One may name a folder above the
    # cache, as long as its exclusions leave the cache out.
    for candidate in _candidates(reports):
        for cache in expected_row:
            above = {cache, *cache.parents}
            assert cache not in candidate.path.parents, f"asked about {candidate.path}"
            assert candidate.path not in above or not above.isdisjoint(candidate.excluding), (
                f"{cache} would be judged as part of {candidate.path}"
            )


@given(parsers.parse('a Kotlin project with "{marker}" and a "{folder}" folder'))
def a_kotlin_project(machine: Machine, marker: str, folder: str) -> None:
    _write(machine, f"Sites/kotlin-app/{marker}", f"Sites/kotlin-app/{folder}/libs/app.jar")
    # An older project in Groovy, and a folder that only shares the name.
    _write(machine, "Sites/groovy-app/build.gradle", "Sites/groovy-app/build/libs/app.jar")
    _write(machine, "Sites/boat/build/plan-of-the-hull.txt")


@given("a folder two levels below a place that a rule names with one star")
def a_folder_two_levels_below(machine: Machine) -> None:
    # The conda rule reads "~/*/pkgs". The second one sits in a copy of an old laptop.
    for conda in ("miniforge3", "old-laptop/miniforge3"):
        _write(machine, f"{conda}/conda-meta/history", f"{conda}/pkgs/numpy-2.1.0/lib/numpy.so")


@then(parsers.parse('the Gradle rule names that "{folder}" folder'))
def the_gradle_rule_names(reports: list[ScanNode], machine: Machine, folder: str) -> None:
    assert _named_by(reports, machine, "gradle-build") == {
        f"Sites/kotlin-app/{folder}",
        "Sites/groovy-app/build",
    }


@then("the rule with the star does not name the folder two levels down")
def the_star_stays_in_one_level(reports: list[ScanNode], machine: Machine) -> None:
    assert _named_by(reports, machine, "conda-pkgs") == {"miniforge3/pkgs"}
