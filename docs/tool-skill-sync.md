# Tool / Skill lifecycle contract v2

## Owner and authority

工具链权威实行单一职责拆分：

- `agent-toolchain`（PyPI 包 `coding-agent-toolchain`）是 `toolchain_compatibility.json`、跨工具
  `manifests/<tool>/tool_skill_manifest.json`、以及维护 CLI（`tool-skill-sync`、`tool-temp-dir`、
  `workflow_health`）的唯一权威来源。
- `git-finalizer` 仅拥有 `git-finalize` 交付引擎、自身 `tool_cli_contract.json` 与 `tool_skill_manifest.json`，
  以及唯一 active canonical `git-change-delivery` Skill 源码（`skills/git-change-delivery/`）和
  deprecated compatibility shim（`skills/three-tool-git-workflow/`）。本仓库保留的 `./tool-skill-sync` /
  `./tool-temp-dir` 仅作兼容委托入口与独立 CI 的自清单校验回退。
- Context Loader 与 Snapshot Runner 仍只拥有各自实现与各自的 `tool_cli_contract.json`。

每个工具仓库只保存自己的 `tool_cli_contract.json`。`git-finalizer` 在仓库根保留自身的
`tool_skill_manifest.json`；跨工具 compatibility 矩阵与各工具的 manifest pin 统一由 `agent-toolchain`
在 `toolchain_compatibility.json` 与 `manifests/<tool>/tool_skill_manifest.json` 持有，并按字节 pin
对端已发布 contract 的 `public_cli_contract_sha256`、`tool_version` 与同一 canonical Skill payload。
installed Skill 是同步副本，不能人工编辑。

canonical manifest 的 `tool_commit` 固定为 `@release`，因为被跟踪文件无法无循环地包含“含有
自身的 commit OID”。构建 bundle 时，Skill Sync 将它物化为 exact full HEAD OID；只有显式
`--allow-dirty-source` 的隔离验收 bundle 使用 `worktree:<HEAD>` 并标记
`source_state=dirty_test_only`，不得作为正式 release。

`canonical_skill_sha256` 是 canonical Skill 以下有序 payload 行的 SHA-256：

```text
<file-sha256><two spaces><relative-path>\n
```

范围为 `SKILL.md`、`quick_validate.py`、`unpublished_queue.py` 与四个 active references；
compatibility shim 的独立 SHA-256 由 ToolSkillManifest v2 绑定，并随 bundle/production pair 一起
验证和安装。

## Contract 升格规则

- 单个工具的 public CLI contract 演进（其 `tool_cli_contract.json` 的 `contract_version` 变化或
  surface 增删）：在同一提交内更新该工具自身 contract 文件、`toolchain_compatibility.json` 顶层
  `<tool>_contract_version` 与 `tools.<tool>.public_cli_contract_version`、以及拥有该 contract 的
  manifest 的 `public_cli_contract_sha256` 字节 pin；这不改变 `toolchain_contract_version`。
- canonical Skill payload 的任何编辑：重算 payload tree hash，并在同一提交内重绑 root manifest 与
  两个 mirror manifest 的 `canonical_skill_sha256`；三个 manifest 必须继续绑定同一 payload。
- `toolchain_contract_version` 只在跨工具绑定语义变化时升格——即 manifest schema、workflow Skill
  contract 语义或 Worktree Controller binding 规则本身变化。per-tool contract 版本推进不属于升格。
  升格必须在同一提交内原子完成：`tool_skill_sync.check_tool` 的受支持版本集合与 controller
  binding 分支、`toolchain_compatibility.json`、全部 manifest 的
  `compatible_toolchain_contract_version`、以及相关测试。当前受支持集合为 1–6；v4 起要求
  Worktree Controller contract 2，v5 起固定为 3，该数字是 adapter binding，独立于 WC CLI contract；v6 的 runtime requirements 另行校验
  实际 active Controller 的 CLI、capability 与 storage 合同。

## Commands

```bash
./tool-skill-sync --source-root /absolute/projects --source-repo git-finalizer=/absolute/worktree check --source-only git-finalizer
./tool-skill-sync status
./tool-skill-sync doctor --repo /absolute/checkout --summary
./tool-skill-sync skill-check [--strict-clients]
./tool-skill-sync skill-install
./tool-skill-sync check <context-loader|snapshot-runner|git-finalizer>
./tool-skill-sync --install-root <isolated-root> install <tool> --allow-dirty-source
./tool-skill-sync --install-root <isolated-root> rollback <tool>
./tool-skill-sync install <tool> --activate-production
./tool-skill-sync rollback <tool> --activate-production
./tool-skill-sync upgrade <tool> [--dry-run]
```

`skill-check` 的顶层 `status` 与默认退出码（`status == "PASS"` 返回 `0`，否则返回 `1`）仅反映共享根
`--agents-root` 内受管 Skill payload 与谱系校验结果，以保持既有调用方兼容；多客户端暴露状态由独立字段
`client_status`（优先级 `FAIL > DRIFT > PASS > SKIP`）与 `clients_summary`（含各状态计数与分组列表）汇总，
需要把客户端 `DRIFT`/`FAIL` 纳入失败退出码时可显式传入 `--strict-clients`。客户端支持
`--codex-home`、`--claude-home`、`--gemini-home`、`--cursor-home`、`--qoder-home` 与 `--qoder-cn-home`
覆盖：`codex`、`cursor` 与 `qoder` 识别 `~/.agents/skills` 原生发现且严格拦截残留断链/错链/遮蔽目录；
`claude` 与 `qoder-cn` 维护并校验逐 Skill 符号链接（禁止整根链接）；`gemini`（AGY）按官方
`~/.gemini/config/skills.json` 的 `entries: [{"path": "..."}]` 架构无损读写（兼容读取旧 `paths`/`skillPaths`/`skills`）。

`status` 只读取 canonical source、PATH 中 stable entries 与 active Skill，输出 `none`、
`binary_only`、`skill_only` 或 `incompatible`。`check` 对 schema、tool/version、entrypoints、Skill
和 CLI hashes、install target 及 toolchain contract version fail closed，不静默修复；它同时校验
canonical source contract 与已安装生产状态，`--source-only` 仅在无安装的构建环境跳过后者。
`check` 与 `doctor` 共用同一只读文件校验：源码工具的全部 executable/sidecar 必须与
canonical 字节一致，Python console scripts 的 runtime 必须匹配已安装 wheel `RECORD`。
仅版本输出一致不能证明安装完整；这两条检查都不安装或修复文件。

从 `tool-skill-sync` 2.1.2 起，同一 runtime 可有主包及其依赖的多个 distribution；检查逐一
验证每份 `RECORD`，任一缺失、没有可验证文件或文件摘要不符仍拒绝。单包结果保留
`dist_info`，多包结果使用 `dist_infos` 列表；`verified_files` 是全部已验证文件数。

`upgrade` 是 `python_console_scripts` 工具的唯一生产升级入口，用于消除手工 `uv tool install`
造成的 CLI 中断与符号链接修复。它先读取现有 uv receipt，保留 `UV_TOOL_BIN_DIR`、index 列表和
`no-build`，再以 `uv tool install --force` 安装 manifest 声明的版本——`--reinstall` 会先卸载再
校验 entrypoint 冲突，可能让生产短暂没有可用 CLI，因此不使用。安装后校验全部 entrypoint、版本、
receipt 的 bin 目录/index/no-build、符号链接目标，以及 site-packages 对已发布 wheel `RECORD` 的
逐文件 SHA-256。任一校验失败即重新安装上一版本并 fail closed。

## ToolReleaseBundle and activation

每个 versioned bundle 包含：

```text
SKILL.md
references/ and Skill helpers
compatibility/three-tool-git-workflow/SKILL.md
executable/ or executable_identity.json
tool_cli_contract.json
tool_skill_manifest.json
release_manifest.json
```

Python package 工具绑定并验证现有 console-script identity，不复制 venv；Git Finalizer bundle
绑定正式脚本、所有 sidecar、`tool-skill-sync` 和 `tool-temp-dir` 实现。

`tool-temp-dir` 有独立版本。清理 socket 必须逐项使用 `--allow-owned-fixture-socket` 指定规范
相对路径；普通登记根仍仅接受 numbered pytest fixture 内的路径。创建登记的 prefix 含
`fixture`、`profile`、`profiling`、`pytest`、`test` 或 `tests` 独立 token 时，沿用 FIFO 的
fixture 根分类，亦接受测试基目录中的精确 socket 路径（例如 `project/pytest/s0` 或
`shards/run/0/pt/s0`）。分类只读取验证过的创建记录；不按当前目录名重新推断。全部路径仍须为
本工具登记根内、同 UID/device 的实际 socket，且未被绑定；未知活动、漏列 socket、身份漂移
或不完整扫描均拒绝删除。默认清理不接受 socket，源文件变更仍通过所属 bundle 安装后生效。

对于 `wcs.run/0/pt/test_case0/pipe` 等嵌套、自定义名称的 pytest 基目录，1.0.7 可用
`--pytest-basetemp wcs.run/0/pt` 显式声明；多处分片可重复此参数。它必须指向登记根内实际存在、
同 UID/device 的规范相对目录，仅其直接 `test_*<数字>` 子目录的后代获得 fixture 范围。
FIFO 仍需 `--allow-owned-fixture-fifo`；socket 仍需逐项指定且证明未绑定。普通文件、目录、
symlink 不因此获得特殊文件权限，未声明的 sibling 或未知条目仍阻断整次清理。删除前重新核对
声明目录的 identity。先用相同参数执行 `dry-run-cleanup` 审阅完整列表，再执行 `cleanup`；
不要重命名历史目录、改登记记录或用通配符扩大范围。旧参数和默认拒绝保持不变。

`release_manifest.json` 记录 exact tool identity、binary/entry SHA、Skill SHA、CLI contract SHA 和
materialized manifest SHA，且不含 timestamp 或 developer-specific path。

`install` 在 managed root 内 stage → hash/schema verify → smoke → rename immutable bundle，随后先
保留旧 pair 为 `PREVIOUS`，再以 `os.replace` 原子切换 pair-level `CURRENT` symlink。任何 stage、
verify 或 smoke 失败都不会替换 `CURRENT`。`rollback` 先完整验证 `PREVIOUS`，再把 binary/identity
与 Skill 作为同一个 bundle 回切；禁止单独回退 Skill。

默认 `install` 仍只切换 managed bundle，便于隔离验收。显式 `--activate-production` 在 bundle
完整验证与 smoke 后，事务化安装 active Skill；对 Python package 工具只验证已安装 console
scripts 的版本并保留其稳定入口，对 Git Finalizer 同步安装 executable、snapshot companion、
Skill Sync。入口改名时必须已有验证过的旧 bundle；先验证新入口，再移除内容与旧 bundle 完全匹配的退役文件。安装前保存新旧 target 集合的并集，任一写入、验证或 `KeyboardInterrupt` 都恢复
旧 pair；成功后才更新 managed `CURRENT` 与 production `PREVIOUS`。`rollback
--activate-production` 同步恢复完整 pair，禁止只回退 Skill。

install/rollback 在整个读旧状态、备份、替换、验证与指针更新期间持有部署锁。production
事务与 `tool-skill-sync skill-install` 共用 Skill 根目录锁；
后者也复用同一 payload 验证实现，文件中途写入失败会阻止污染并保留既有状态。

Git Finalizer 的生产文件集另外使用 stable bin 目录中的 `.git-finalizer-execution.lock`：
安装、恢复和 rollback 替换文件期间持有 exclusive lock，支持该协议的 CLI 调用持有 shared
lock（`O_CLOEXEC`，避免泄露到子进程）直到进程结束，避免运行中混用版本。锁文件是持久的 owned regular file，
不纳入可替换 payload；安装不会删除它。独占获取带有限超时，`--version` / `--help` 不进入执行锁。

production Skill 写入受 trusted-state gate 约束：任一激活写入前，installed
payload tree 必须等于本次 bundle、等于 `RELEASED_CANONICAL_SKILL_SHA256` 中已发布 canonical
谱系、等于 CURRENT pointer bundle（受管回切/重装），或整个 Skill 尚不存在；否则以
`unknown content drift` fail closed，逐文件输出 live digest，backup 也不会创建。payload
不完整（部分 managed 文件缺失）同样拒绝。`rollback --activate-production` 在恢复前对
CURRENT pair 做逐 target 验证，同样拒绝已漂移的 production 状态。人工漂移必须先捕获分类，
再显式处置，任何生产入口都不静默覆盖。

## Unified release gate

三个 owner 的发布按以下 gate 执行；每步失败停止：

```text
CLI contract check
→ ToolSkillManifest / toolchain compatibility check
→ project tests, lint, types and shell checks as applicable
→ code + Skill + contracts committed
→ remote publish and exact OID verification
→ versioned ToolReleaseBundle
→ Skill Sync managed install / explicit production activation
→ installed smoke
→ release receipt
```

单仓库 CI 运行本仓库的 contract tests；需要三个 checkout 的 bundle/compatibility gate 在共同
release workspace 运行。现有生产发布脚本不被隐式改写。

## Installed workflow and instruction check

`tool-skill-sync doctor --repo <actual-checkout> --summary` is a read-only deployment gate.
Exit 0 means the selected three-tool source manifests, actual binaries/sidecars, shared Skill,
reviewed external Controller requirements and instruction discovery budget pass. Exit 1 reports
component failures; it never installs, activates, commits, changes instructions or mutates a checkout.
Use the full JSON only to investigate a named component. `--previous-fingerprint <sha256>` reports
whether observed content changed; it cannot attest what a running model has loaded.

The three managed tools keep their independent software/CLI versions. Toolchain contract v6 adds
`runtime_requirements.worktree-controller` with separate accepted CLI contracts, storage layouts
and required capability versions (`>=` forward-compatible check). The `worktree_controller_adapter_version` field names the
integration-adapter contract, not the WC CLI contract. Doctor observes the actual active pinned
runtime and frozen contract, validates installed RECORD content, and reports its source checkout
as a candidate separately. It does not activate a source HEAD, infer compatibility from software
version alone, or treat equal CLI numbers as sufficient.

A shortened hexadecimal runtime directory is accepted only when exactly one installed Git
`direct_url.json` supplies a matching full commit and a fixed requested revision. Doctor uses
that full commit for the existing frozen-contract and Skill checks; missing, ambiguous, mismatched
or branch-based origin metadata remains a failure. It never changes the active runtime.

WC's managed installer may publish `controller-source.json` beside a versioned runtime, using
`controller-runtime-source/v1`. Doctor consumes that public locator to select the canonical source
repository for the **installed commit**, independently of the default source-root candidate.
The canonical, current-user-owned manifest binds the exact commit, Git common directory, single
history root, frozen CLI-contract SHA-256 and Skill SHA-256. Git source, installed RECORD, runtime
capabilities and the shared Skill are still checked. An unsafe, unknown, mismatched or drifting
manifest fails; it never silently falls back. Absence preserves the legacy source-root behavior.
This is installation provenance, not Controller lifecycle data or activation authority.

Source-file tools verify all deployed executable/sidecar bytes, including Skill Sync. Python tools
verify installed wheel RECORD content in addition to entrypoint versions. WC remains owned by its
official stage/rollout/activate flow. A simultaneous WC development line can change its source
without changing the active runtime; only dependent incompatible operations are blocked.

Doctor resolves global override precedence, repository root-to-cwd instruction scope, real paths,
shared personal Skills and optional Claude bridge. It reports instruction byte limits and uncommitted
instruction changes in registered checkouts (bounded to 64). Such pending work is not integrated
main. A differing checkout AGENTS is a review signal, not permission to overwrite branch-specific
rules. No content is copied into other checkouts. The global task-start/resume rule invokes this
gate and rereads changed files; no watcher, daemon, hook replacement or background upgrade is added.

The v6 source gate validates the independent Controller requirements before any install. The doctor
also binds the installed lifecycle Skill to the active Controller commit and refuses a mixed
observation if the active pointer changes during its probe. Source checkout edits never select a new
runtime. A linked checkout fingerprint includes canonical governance references, so a canonical update
requires a reread even while the branch's own instructions remain unchanged.

## Exact released package metadata

A concurrently edited Python tool checkout need not be reset/stashed or copied to install a known
release. `--source-ref <tool>=<full-commit-oid>` reads only `pyproject.toml` and
`tool_cli_contract.json` directly from that local commit. The tool must be a Python console-script
package; Git Finalizer's source-file payload still requires a clean committed source checkout.
The pinned metadata must match the selected manifest's version, CLI hash and entrypoints.
No Git checkout, ref, index or working file changes. Bundle provenance records the selected OID;
the owner Skill source must still be clean. Arbitrary dirty sources remain test-only.

Example after the exact released OID has been reviewed:

`tool-skill-sync --source-ref snapshot-runner=<full-commit-oid> upgrade snapshot-runner --dry-run`

Use the same pin for actual upgrade and managed install/activation. Upgrade now validates the source
contract before invoking the package installer. Finish with installed smoke and doctor. Do not treat
a package install as instruction integration, or advance a manifest solely to silence a failing gate.
