# Documentation map

There is one documentation source of truth for each concern:

| Concern | Canonical document |
|---|---|
| Repository layout and dependency direction | [`product/FOLDER_STRUCTURE.txt`](product/FOLDER_STRUCTURE.txt) |
| Work order, release contract, and gates | [`product/PROJECT_MANAGEMENT.txt`](product/PROJECT_MANAGEMENT.txt) |
| Platform milestones and post-pilot priorities | [`01-platform/ROADMAP.md`](01-platform/ROADMAP.md) |
| Runtime boundaries | [`01-platform/ARCHITECTURE.md`](01-platform/ARCHITECTURE.md) |
| Receptionist in/out of scope | [`modules/receptionist/MVP_SCOPE.md`](modules/receptionist/MVP_SCOPE.md) |

`docs/01-platform/` contains platform design and operations. Module-specific
requirements belong under `docs/modules/<module>/`. Business notes and
imported planning material are reference-only; they do not override the
canonical scope or release gates.

Do not create a second `01-planning/` tree or duplicate a roadmap at the
repository root. When a document becomes obsolete, mark it as historical or
remove it rather than maintaining two competing versions.
