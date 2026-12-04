# ZEFM Python — ServPak migration and release checklist

Updated 2026-12-03. This is a functional-scope review, not a claim of
byte-for-byte Java parity or a completed regression run.

## Design constraints

Keep ZEFM lightweight: Tk desktop, curses terminal editor, local browser,
ordinary UTF-8 files, JSON persistence, and optional pandas analysis.
No SQL server, Java runtime or heavyweight UI framework required.
Use external specialist tools only as needed.

## Source of truth

The active historical Java sources are in
`usr/Project/ServPakDir/ServPak/jv/`. Ignore historical distribution
diffs when assessing current migration scope. The GitHub code search for
`package ServPak.jv` located the classes below. The source index is not
a guaranteed exhaustive directory listing; earlier port records and the
current route registry were also consulted.

## Functional crosswalk

| Legacy class(es) | Python disposition |
|---|---|
| GoFM, FileOps | Local directory listing, paging, search, copy, move, rename, trash and restore; browser tabs user-tested |
| WebEdit, ShowNotes | Browser text editing and file/word notes; original SQL mechanism not retained |
| ShowFile | Listing already displays file size and modification time |
| Search, Webgrep | Local filename/content search; specialized database-backed search is not a parity requirement |
| Dictionary | UTF-8 dictionaries and language tools; recovery of original lexical data is a separate task |
| MKcal, Diary, DiaryOut | Local calendar, diary, search, agenda and ICS interchange |
| DBgo, DBM | Editable JSON database and pandas browsing/filter/sort/group/export |
| DBrcops | Row insertion/deletion, field addition, temporary row/column selection and transposition; no claim of permanent row/column swaps, column deletion/import, or skeleton parity |
| DBanalyze | Column statistics, row totals/means, transpose; specialized standardized scoring, interpolation and grade distribution not ported exactly |
| FormEntry | Generic database creation/import and row editing replace old colon-delimited append forms |
| Query | Selective structured-data navigation, external query tools where useful; no claim of full XQuery parity |
| MySQL | Replaced by ordinary files, JSON and in-memory analysis |
| Email, SendEmail, SentMail | Local archive reader and existing external mail workflow; old send/fetch functionality deliberately not revived |
| Logging, Registering | Legacy network login and registration not carried over; local loopback service with root confinement and CSRF |
| Install, InstallW | Legacy Java installation workflows replaced by Python setup instructions |
| ReadClass, MakDox | Java-specific inspection/comment generation: recommend leaving out unless explicitly needed |
| ShowArgs, Test | Legacy request echo/date diagnostics; recommend no standalone user-facing replacement |

Direct source reads in this review: Install, ReadClass, DBgo, DBM,
DBanalyze, DBrcops, FormEntry, MakDox, Logging, Registering, ShowArgs,
Test and ShowFile. Other entries use source index and earlier documented
migration work; they require further source inspection if exact parity
is requested. GoFM source was verified in the preceding browser-tab
increment. GoDot.java was not found at this ServPak path; document
plugins under Plugins/ should be audited separately if required.

## Remaining scope decisions (optional, not automatic release blockers)

- Original grading/scoring: DBanalyze centers each selected numeric
  column, scales by its population standard deviation, sums standardized
  values and rescales relative to the maximum and desired mean. It also
  has interpolation and grade-distribution functions. These are separate
  from ordinary pandas totals and means; do not silently replace them
  with a different formula or reintroduce a grading subsystem.
- DBrcops includes permanent exchange of rows/columns, column deletion,
  column import and skeleton creation. The current DataFrame view
  transposes or projects records without modifying source; this is not
  the same operation. Add permanent schema manipulation only on demand.
- Preserve access to legacy XML documents, but do not revive the old
  XML-table/report stack solely to attain class parity.
- Do not bring back Java installation, Java class inspection, old
  network registration, legacy mail delivery or remote file operations
  without an explicit requirement.

## Release validation

User-confirmed: normal ZEFM browser-tab operation; terminal mode and
live line count/end-relative navigation; mouse-wheel scrolling in the
File Chooser's Change Folder popup. Many earlier editor/file/data
workflows were verified interactively during development.

Pending:
- Run the complete test suite from python/:
  `python3 -m unittest discover -s tests -v`.
- Exercise RTL with mixed Hebrew/Yiddish, Latin and punctuation; verify
  logical UTF-8 order on save/reopen and original Alt keymap behavior.
  Tk alignment and browser bidi editing must be distinguished.
- Verify independent browser edit sessions and stale revision handling,
  database import/edit/delete/backup, numeric calculations and printing.
- Smoke-test Linux, macOS, and Alpine; document dependency versions and
  unsupported older Python versions rather than promise universal support.
- Current README quick start and optional dependencies are documented.
  Validate the installation instructions on each target platform; update
  the remaining historical feature documents where needed.
- Review menu placeholders; do not remove retained commands without
  checking their purpose.

Do not tag a stable 1.0 release until the release checks are completed.
The checklist is documentation, not evidence that pending tests passed.
