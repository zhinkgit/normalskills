# DIDA CLI 读取与回填

以下说明基于官方 `dida` CLI（验证版本 `0.1.16`），如版本差异请以本机 `dida --help` 及各子命令 `--help` 输出为准。

## 基础读取命令（Linux / macOS / 常规环境）

```bash
dida auth status
dida project list --json
dida tag list --json
dida project data "$projectId" --json
dida task get "$projectId" "$taskId" --json
```

### Windows PowerShell 适配（避免多行中文截断）

在 Windows 上，`dida.cmd` 包装器经 `cmd.exe` 传递含换行或引号的多行中文参数时可能发生截断。建议在 PowerShell（推荐 PowerShell 7）中直接用 `node.exe` 调用底层入口，并以变量传参：

```powershell
$cli = Join-Path (Split-Path (Get-Command dida.cmd).Source) 'node_modules/@suibiji/dida-cli/dist/index.js'
node.exe $cli auth status
node.exe $cli project list --json
node.exe $cli tag list --json
node.exe $cli project data $projectId --json
node.exe $cli task get $projectId $taskId --json
```

## 认证、超时与查询注意

- **认证与无交互退出**：以 `auth status` 及实际读取成功为准。若未登录或认证失效，不要在后台自动化会话里静默卡在 OAuth 浏览器回调（本机回调等待超时约 3 分钟），应直接中止并提示用户手动执行 `dida auth login`。命令、日志和回复中严禁输出令牌。
- **调用超时**：CLI 请求默认无显式短超时，建议在调用层设置合理超时（如 30～60 秒）。写入命令若超时，必须先通过 `task get` 查明实际落库状态，再决定是否重试。
- **父子任务与历史任务**：可用 `task search` 按名称和清单初筛，再用 `task get` 读取完整任务。搜索结果可能缺少子任务，须沿父任务的 `childIds` 逐项补读。查历史已完成任务时先看 `task completed --help`，按清单和日期范围查询。
- **分类标签**：如需创建缺少的分类标签，先用 `tag list --json` 核对其 `name` 与 `label`，再按 `tag create --help` 创建一次；绑定任务时使用标签的 `name`。

## 逐条回填与并发限制

> **并发覆盖限制**：`dida task update` 提交整段正文（`--content` / `--desc`）和完整标签集合（`--tags`），底层接口没有版本/ETag 条件更新校验。写入前回读只能缩小冲突窗口，无法消除“读后写前”的并发覆盖。协作频繁的任务建议在对话中交付草稿，或与协作者约定写入窗口后再执行写回。

1. **写入前回读合并**：执行 `task get` 读取最新快照，核对问题主体仍对应本次结论。若其他字段有变动，在最新版本上合并目标字段与标签并集（目标写入值已存在时直接跳过写操作）。
2. **字段落点保护**：正文只存在于 `desc` 或清单项 `items` 时，保留其原结构。若 `content` 无这两个字段且其他位置也没有同名字段，可在 `content` 补写；字段在 `desc` 时按同样完整文本合并规则改用 `--desc`；字段位于清单项或位置有歧义时，先确认安全更新方式再动。
3. **只传变更字段**：仅标签或仅正文变化时只传对应选项。

Linux / macOS 示例：

```bash
dida task update "$taskId" --id "$taskId" --project "$projectId" --content="$content" --tags="$tagCsv" --json
dida task get "$projectId" "$taskId" --json
```

Windows PowerShell 示例（直调 `node.exe`）：

```powershell
$tagCsv = $tagNames -join ','
node.exe $cli task update $taskId --id $taskId --project $projectId "--content=$content" "--tags=$tagCsv" --json
node.exe $cli task get $projectId $taskId --json
```

4. **独立回读验证**：更新后立刻用 `task get` 核对正文、标签、父子关系、状态及完成时间。发现疑似覆盖他人更新、状态变化或正文截断时，立即列明差异并暂停该条。
