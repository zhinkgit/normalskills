# DIDA CLI 读取与回填

以下命令适用于本机 Windows PowerShell 7 和 DIDA CLI 0.1.16。其他安装方式用本机可用的等效入口及当前帮助。

```powershell
$cli = Join-Path (Split-Path (Get-Command dida.cmd).Source) 'node_modules/@suibiji/dida-cli/dist/index.js'
node.exe $cli auth status
node.exe $cli project list --json
node.exe $cli tag list --json
node.exe $cli project data $projectId --json
node.exe $cli task get $projectId $taskId --json
```

- 以实际读取成功为准。认证失效时按 `dida auth login` 的 OAuth 流程恢复，遇到需要手动登录或授权的步骤交给用户。命令、日志和回复里省略令牌。
- 或用 `task search` 按名称和清单初筛，再用 `task get` 读原任务。搜索结果可能缺少子任务，应继续沿父任务的 `childIds` 读取。需要历史任务时，查看 `task completed --help`，指定清单和日期。
- 如需创建缺少的分类标签，先用 `tag list --json` 核对其 `name` 和 `label`，再按当前 `tag create --help` 创建一次。绑定时使用标签的 `name`。

## 逐条回填

1. 用 `task get` 回读。比较本次核查用的快照，确认问题内容和待回填字段仍对应同一结论。其他字段有变动时以最新版本合并。用最新正文生成 `$content`，用原标签与分类标签并集生成 `$tagNames`。
2. 正文只存在于 `desc` 或清单项 `items` 时，保留其原结构。若正文 `content` 无这两个字段、其他位置也没有同名字段，可在 `content` 补写。字段在 `desc` 时按同样的完整文本合并规则用 `--desc`。字段实际存于清单项或位置有歧义时，先确认能安全更新对应结构。
3. 使用 PowerShell 7 直接调用 `node.exe`，用变量传整段文本，避免经过 `dida.cmd`、`cmd.exe` 或拼接后重新解释命令。此前 `dida.cmd` 传递多行中文曾截断。 `--content` 替换整个正文，`--tags` 提交完整标签集合。仅标签或文本变化时只传对应选项。目标写入值已存在时跳过写操作。

```powershell
$tagCsv = $tagNames -join ','
node.exe $cli task update $taskId --id $taskId --project $projectId "--content=$content" "--tags=$tagCsv" --json
node.exe $cli task get $projectId $taskId --json
```

4. 用独立回读验证正文、标签、父子关系及状态和完成时间。遇到服务端状态漂移或写入超时，先读取实际结果，再决定是否可以用最新快照重试一次。发现可能覆盖他人更新、状态变化或正文截断时，列明实际差异并暂停该条。
