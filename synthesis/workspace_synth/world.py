"""A finite set of invented profiles and linked data for the shared world compiler."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

from tweval.state import WorkspaceState
from tweval.worlds import compile_world, lint_world

from .common import digest, encode

# A role changes the work, vocabulary, objects and amounts in every service.
SECTORS = (
    ("lighting designer", "rehearsal", "gels", "stage cues"),
    ("bike mechanic", "repair clinic", "brake pads", "spare wheels"),
    ("volunteer lead", "river cleanup", "gloves", "pickup routes"),
    ("gallery registrar", "installation", "mounts", "loan forms"),
    ("kitchen manager", "supper club", "aprons", "table settings"),
    ("pottery tutor", "studio class", "brushes", "kiln slots"),
    ("trail steward", "path survey", "markers", "waypoints"),
    ("sound engineer", "listening session", "cables", "input levels"),
    ("nursery lead", "plant swap", "trays", "plant labels"),
    ("bookbinder", "binding workshop", "awls", "paper sizes"),
    ("sailing coach", "regatta", "vests", "boat assignments"),
    ("games host", "tournament", "timers", "team brackets"),
    ("wardrobe assistant", "costume fitting", "hangers", "return dates"),
    ("museum educator", "open day", "passes", "tour times"),
    ("print technician", "poster run", "screens", "ink colors"),
    ("choir director", "recital", "folders", "voice parts"),
    ("camera operator", "location shoot", "batteries", "release forms"),
    ("café owner", "tasting", "cups", "brew recipes"),
    ("outreach worker", "book drive", "crates", "collection points"),
    ("market coordinator", "street fair", "awnings", "stall permits"),
)
BRANDS = (
    "Fern Kite",
    "Plum Hill",
    "Glass Orchard",
    "Sparrow Bend",
    "Frost Bell",
    "June Moss",
    "Coral Field",
    "Amber Loom",
    "Orchid Rail",
    "Cedar Echo",
    "Mint Arch",
    "Crane Bay",
    "Snowdrop Row",
    "Tern Loft",
    "Walnut Key",
    "Blue Sprig",
    "Lemon Oak",
    "Birch Seal",
    "Cloud Nest",
    "Foxgrove",
    "Bramble Quay",
    "Meadow Ink",
    "Sunlit Cove",
)
RESERVE = ("Indigo Elm", "Olive Frost", "Aspen Wave")
GIVEN = "Aro Kiva Venn Noli Orli Teva Luni Zeno Bex Jori Emri Davi Fia Ren Tavi Sora Lumi Noa Cal Rue Nika Vale Kit Asa Lio".split()  # noqa: SIM905
FAMILY = "Sable Vireo Thorne Peal Flume Glade Nacre Rill Oriel Loom Vale Wren Dell Gable Fen Cairn Moss Grove Ives Bay".split()  # noqa: SIM905
CONTACTS = "Bram Wave Day Field Ember Gray Banks Finch Hale Twig Aspen Ford Dune Wick Snow Lake Linn Hayes Beck Holt".split()  # noqa: SIM905
PARTNERS = "Rowe Sage Dale Bright Crow Leaf Winn Hill Lark Bell Moon Flint Page Lane Shaw Rock Pike Dew Alden Elm".split()  # noqa: SIM905
REGIONS = (
    ("Europe/Dublin", "en-IE"),
    ("Pacific/Auckland", "en-NZ"),
    ("America/New_York", "en-US"),
    ("Asia/Kolkata", "en-IN"),
    ("America/Vancouver", "en-CA"),
    ("Australia/Adelaide", "en-AU"),
    ("Africa/Nairobi", "en-KE"),
    ("Asia/Singapore", "en-SG"),
    ("Europe/London", "en-GB"),
    ("America/St_Johns", "en-CA"),
)
STYLES = ("direct", "polite", "casual", "brief")


@dataclass(frozen=True)
class Profile:
    index: int
    split: str
    name: str
    email: str
    role: str
    style: str
    account: str
    zone: str
    locale: str
    now: datetime
    project: str
    item: str
    detail: str
    contact: str
    other: str
    recipient: str
    room: str
    quantity: int
    required: int
    clutter: int
    ambiguous: bool

    @property
    def key(self) -> str:
        return f"studio-{self.index:03d}"

    @property
    def event(self) -> str:
        return self.project + " briefing"

    @property
    def existing(self) -> str:
        return "Check " + self.detail + " for " + self.project

    @property
    def new(self) -> str:
        return "Pack " + self.item + " for " + self.project

    @property
    def ledger(self) -> str:
        return self.project + " inventory"

    @property
    def stock_status(self) -> str:
        if self.quantity == self.required:
            return "exact"
        return "short" if self.quantity < self.required else "surplus"

    @property
    def deadline(self) -> str:
        return (self.now.date() + timedelta(days=2)).isoformat()


def profile(index: int) -> Profile:
    if not 0 <= index < 500:
        raise ValueError("The local fixture set has profile indices 0 through 499.")
    validation = index % 10 == 9
    brands = RESERVE if validation else BRANDS
    rank = index // 10 if validation else index - index // 10
    # Permutations without replacement keep project names distinct across the pilot.
    slot = (rank * 137 + 47) % (len(brands) * len(SECTORS))
    brand = brands[slot % len(brands)]
    role, activity, item, detail = SECTORS[slot // len(brands)]
    who = (index * 137 + 67) % 500
    name = f"{GIVEN[who % 25]} {FAMILY[who // 25]}"
    bits = bytes.fromhex(digest(["synthetic-studio-v1", index]))
    zone, locale = REGIONS[bits[0] % len(REGIONS)]
    now = datetime(2028, 1, 1, 8 + bits[1] % 9, 15, tzinfo=ZoneInfo(zone)) + timedelta(
        days=int.from_bytes(bits[2:4]) % 360
    )
    contact = GIVEN[(who + 7) % 25]
    family = CONTACTS[(who // 25 + 3) % 20]
    domain = brand.replace(" ", "").lower() + ".invalid"
    account = "personal" if bits[4] % 4 == 0 else "workspace"
    qty = 3 + bits[5] % 43
    needed = qty + 1 + bits[9] % 21
    match bits[11] % 5:
        case 1:
            needed = qty
        case 3:
            needed = qty - 1 - bits[9] % (qty - 1)
    venue = ("Annex", "Loft", "Pavilion", "Workshop", "Hall", "Terrace")[bits[6] % 6]
    return Profile(
        index,
        "validation" if validation else "train",
        name,
        name.lower().replace(" ", ".")
        + "@"
        + ("post.invalid" if account == "personal" else domain),
        role,
        STYLES[bits[7] % len(STYLES)],
        account,
        zone,
        locale,
        now,
        f"{brand} {activity}",
        item,
        detail,
        f"{contact} {family}",
        f"{contact} {PARTNERS[(who // 25 + 11) % 20]}",
        f"{contact}.{family}@{domain}".lower(),
        f"{venue} {1 + bits[8] % 16}",
        qty,
        needed,
        2 + bits[10] % 5,
        bits[12] % 4 != 0,
    )


def sections(p: Profile) -> dict[str, dict]:
    """Return only newly authored compiler inputs. No workspace discovery or template loading."""
    colleague = {"ref": "lead", "name": p.contact, "email": p.recipient, "role": "coordinator"}
    if p.account == "workspace":
        colleague["directory_source"] = "DOMAIN_PROFILE"
    contacts = [
        colleague,
        {
            "ref": "other",
            "name": p.other,
            "email": p.other.lower().replace(" ", ".") + "@partners.invalid",
        },
    ]
    for i, label in enumerate(
        ("Print desk", "Venue office", "Box rental", "Bike courier")[: p.clutter - 2]
    ):
        contacts.append({"ref": f"vendor{i}", "name": label, "email": f"desk-{i}@{p.key}.invalid"})
    start = (p.now + timedelta(days=3)).replace(hour=14, minute=0)
    old = start - timedelta(days=7)
    yesterday = (p.now - timedelta(days=1)).isoformat()
    created = (p.now - timedelta(days=14)).isoformat()
    tasks = [
        {"ref": f"prep{i}", "title": title, "due": p.now.date().isoformat()}
        for i, title in enumerate(
            (
                "Count supplies",
                "Call the venue",
                "Book transport",
                "Collect receipts",
                "Save a spare copy",
                "Label the boxes",
            )[: p.clutter]
        )
    ]
    tasks.extend(
        [
            {"ref": "other", "title": p.existing, "task_list": "@task_list:archive"},
            {"ref": "current", "title": p.existing, "notes": "Use the revised plan."},
            {
                "ref": "finished",
                "title": p.new + " (trial)",
                "status": "COMPLETED",
                "completed_at": yesterday,
            },
        ]
    )
    # Add incomplete and unrelated background work. The selected scenario never depends on it.
    mail = [
        {
            "ref": f"prior{i}",
            "from": f"@email:vendor{i}",
            "to": ["@email:self"],
            "date": (p.now - timedelta(days=i + 2)).isoformat(),
            "subject": subject,
            "labels": ["INBOX"] if i % 2 else ["INBOX", "UNREAD"],
            "body": note,
        }
        for i, (subject, note) in enumerate(
            (
                ("Proof ready", "We have the revised artwork. Approve the final size when ready."),
                ("Keys", "The side entrance is locked after six. Check in at the desk."),
                ("Missing lid", "One lid was left at the depot. We can include it on Friday."),
                ("Collection window", "Please label each package with the drop-off point."),
            )[: p.clutter - 2]
        )
    ]
    return {
        "persona": {
            "persona": p.key,
            "name": p.name,
            "email": p.email,
            "role": p.role,
            "timezone": p.zone,
            "locale": p.locale,
            "account_type": p.account,
            "now_iso": p.now.isoformat(),
            "world_seed": "studio-only/" + p.key,
        },
        "people": {"contacts": contacts},
        "tasks": {"task_lists": [{"ref": "archive", "title": "Last season"}], "tasks": tasks},
        "calendar": {
            "events": [
                {
                    "ref": "past",
                    "created": created,
                    "updated": created,
                    "summary": p.event,
                    "location": "Old atrium",
                    "start": old.isoformat(),
                    "end": (old + timedelta(hours=1)).isoformat(),
                },
                {
                    "ref": "planned",
                    "summary": p.event,
                    "location": p.room,
                    "description": "Bring the inventory. {{url:sheet:stock}}",
                    "start": start.isoformat(),
                    "end": (start + timedelta(minutes=45)).isoformat(),
                },
                {
                    "ref": "near",
                    "summary": p.event + " rehearsal",
                    "location": "Entrance",
                    "start": (start - timedelta(hours=2)).isoformat(),
                    "end": (start - timedelta(hours=1)).isoformat(),
                },
            ]
        },
        "drive": {"folders": [{"ref": "team", "title": p.project, "created_time": created}]},
        "docs/plan": {
            "title": p.project + " plan",
            "parent": "@folder:team",
            "created_time": created,
            "body": [
                f"Review the {p.detail} with {{{{name:lead}}}}.",
                "Counts are in {{url:sheet:stock}}.",
            ],
        },
        "sheets/stock": {
            "title": p.ledger,
            "parent": "@folder:team",
            "created_time": created,
            "tabs": [
                {
                    "title": "Counts",
                    "rows": [
                        ["Item", "In stock", "Needed"],
                        [p.item, p.quantity, p.required],
                        ["labels", 15, 15],
                    ],
                }
            ],
        },
        "sheets/old": {
            "title": p.ledger + " archived",
            "created_time": created,
            "modified_time": yesterday,
            "tabs": [
                {"title": "Counts", "rows": [["Item", "In stock", "Needed"], [p.item, 81, 81]]}
            ],
        },
        "slides/intro": {
            "title": p.project + " welcome",
            "parent": "@folder:team",
            "created_time": created,
            "slides": [{"title": p.project, "body": f"Welcome to {p.room}."}],
        },
        "gmail": {
            "messages": [
                *mail,
                {
                    "ref": "invite",
                    "from": "@email:lead",
                    "to": ["@email:self"],
                    "date": yesterday,
                    "subject": p.event,
                    "labels": ["INBOX", "UNREAD"],
                    "body": "Please check the live calendar for the room. Plan: {{url:doc:plan}}",
                },
                {
                    "ref": "stale",
                    "from": "@email:other",
                    "to": ["@email:self"],
                    "date": (p.now - timedelta(days=8)).isoformat(),
                    "subject": "Last week's " + p.event,
                    "labels": ["INBOX"],
                    "body": "We used the old atrium.",
                },
            ]
        },
        "chat": {
            "spaces": [
                {
                    "ref": "crew",
                    "display_name": p.project,
                    "create_time": created,
                    "members": ["@email:self", "@email:lead"],
                    "messages": [
                        {
                            "ref": "note",
                            "sender": "@email:lead",
                            "create_time": yesterday,
                            "text": f"Check the {p.item} in {{{{url:sheet:stock}}}} before the briefing.",
                        }
                    ],
                }
            ]
        },
    }


def build_world(p: Profile, prompts: tuple[str, ...] = ()) -> WorkspaceState:
    with TemporaryDirectory(prefix="studio-") as tmp:
        root = Path(tmp)
        for name, body in sections(p).items():
            path = root / (name + ".yaml")
            path.parent.mkdir(exist_ok=True)
            # JSON is a safe, unambiguous YAML subset.
            path.write_text(encode(body), encoding="utf-8")
        problems = lint_world(root, task_prompts=list(prompts))
        if problems:
            raise ValueError(f"{p.key} failed shared world lint: {problems[0]}")
        return compile_world(root)
