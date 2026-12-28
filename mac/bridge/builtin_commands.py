"""Phone command catalogue, checked 2026-12-27 without launching a session.

Claude Code 2.1.354, Codex 0.180.0 and Antigravity CLI 1.6.4.
Checked against the installed command descriptions and the lab's actual
completion lists. A hidden alias can still work when typed manually.

The first group for each agent precedes the user's commands. Other built-ins
are sorted by name at display time. No editor, IDE or terminal setup shortcuts.
"""


def command(name, about, hint="", *, asks=False, careful=False):
    return dict(name="/" + name, about=about, hint=hint, source="builtin", asks=asks, careful=careful)


RESUME = command("resume", "选一个以前的会话接着聊", "[会话]", asks=True)
PERMISSIONS = command("permissions", "查看和调整助手能做的事", asks=True, careful=True)
RENAME = command("rename", "给这段会话换个名字", "[新名字]", asks=True, careful=True)
CLEAR = command("clear", "清空当前对话，重新开始", careful=True)
EXIT = command("exit", "结束这次会话", careful=True)
LOGOUT = command("logout", "退出当前账号", careful=True)
USAGE = command("usage", "查看用量和剩余额度", asks=True)
CONTEXT = command("context", "看看哪些内容占用了上下文", asks=True)
DIFF = command("diff", "查看这次改了哪些文件", asks=True)
EFFORT = command("effort", "调整助手思考的深度", "[深度]", asks=True, careful=True)
HELP = command("help", "查看可用命令和用法", asks=True)
CONFIG = command("config", "查看和修改设置", asks=True, careful=True)
SKILLS = command("skills", "查看可用的技能", asks=True)
THEME = command("theme", "更换配色", asks=True, careful=True)
HOOKS = command("hooks", "查看自动执行的操作", asks=True, careful=True)
TASKS = command("tasks", "查看和管理后台任务", asks=True)
PLUGIN = command("plugin", "查看和管理插件", asks=True, careful=True)
BTW = command("btw", "顺便问一句，不打断手头的任务", "<问题>")
REWIND = command("rewind", "回到之前的一步，可撤销文件改动", asks=True, careful=True)
FORK = command("fork", "复制这段会话，试试另一种做法", "[名字]")
GOAL = command("goal", "设定或查看要持续完成的目标", "[目标]", careful=True)
PLAN = command("plan", "先讨论计划，再动手", "[任务]", asks=True)
MODEL = command("model", "换一个模型", "[模型]", asks=True, careful=True)
MCP = command("mcp", "查看和管理连接的工具", asks=True, careful=True)

COMPACT = command("compact", "把前面的对话压缩成摘要", careful=True)
CD = command("cd", "切换工作文件夹", "<文件夹>")
FAST = command("fast", "切换快速模式，会消耗更多额度", "[on|off]", asks=True, careful=True)
CHANGELOG = command("changelog", "看看最近更新了什么", asks=True)
FEEDBACK = command("feedback", "向开发团队反馈问题", asks=True, careful=True)

USUAL = {
    "claude": (RESUME, MODEL, dict(COMPACT, hint="[要点]"),
               PERMISSIONS, USAGE, PLAN, CLEAR),
    "codex": (RESUME, command("model", "选择模型和思考深度", asks=True, careful=True),
              COMPACT, PERMISSIONS, USAGE,
              command("review", "请助手检查改动，找出问题", "[检查重点]", asks=True),
              command("status", "查看当前设置和用量", asks=True), PLAN, CLEAR),
    "agy": (RESUME, MODEL, EFFORT, COMPACT, PERMISSIONS, USAGE, CONTEXT, PLAN, CLEAR),
}

OTHER = {
    "claude": (
        BTW, CONFIG, CONTEXT, DIFF, EFFORT, EXIT, FORK, GOAL, HELP, HOOKS, LOGOUT, MCP,
        PLUGIN, RENAME, REWIND, SKILLS, TASKS, THEME,
        command("add-dir", "让助手也能访问另一个文件夹", "[文件夹]", asks=True, careful=True),
        command("batch", "把大批同类改动分给多个助手", "<任务>", careful=True),
        command("claude-api", "帮你用 Claude 接口开发应用", "[需求]"),
        command("code-review", "检查代码，找出值得修正的问题", "[范围]"),
        command("color", "给这段会话选个颜色", "[颜色]", asks=True, careful=True),
        command("debug", "排查这次会话出了什么问题", "[问题]"),
        command("doctor", "检查安装和配置是否正常", asks=True),
        command("export", "把对话保存到文件", "[文件名]", asks=True),
        CD, CHANGELOG, FAST, FEEDBACK,
        command("artifacts", "浏览已发布和分享的作品", asks=True),
        command("auto-mode-setup", "为当前环境配置自动模式", careful=True),
        command("autocompact", "设置上下文自动压缩的时机", "[阈值]", asks=True, careful=True),
        command("autofix-pr", "持续检查并修复当前合并请求的问题", careful=True),
        command("background", "把这段会话转到后台运行", careful=True),
        command("branch", "从这里分出一段新会话", "[名字]"),
        command("bug", "报告问题或分享这段会话", asks=True, careful=True),
        command("dataviz", "用图表和看板展示数据", "[要求]"),
        command("deep-research", "深入检索资料并整理成报告", "<问题>", careful=True),
        command("design", "按要求创建一份设计作品", "<要求>", careful=True),
        command("design-sync", "把设计系统同步到 Claude Design", careful=True),
        command("docs", "创建或修改共享文档", "[要求]", careful=True),
        command("fewer-permission-prompts", "预先允许常用的只读操作", careful=True),
        command("import-memory", "从其他助手导入记忆", "[文件]", asks=True, careful=True),
        command("init", "为这个项目写一份 CLAUDE.md", careful=True),
        command("insights", "看看最近是怎么使用 Claude 的"),
        command("list-agents", "查看有哪些子助手"),
        command("loop", "定时重复一项任务", "[间隔] <任务>", careful=True),
        command("memory", "查看和编辑记忆", asks=True, careful=True),
        command("recap", "回顾刚才做了什么"),
        command("sandbox", "查看和调整沙盒限制", asks=True, careful=True),
        command("security-review", "检查当前改动里的安全问题"),
        command("status", "查看版本、账号和连接状态", asks=True),
        command("update-config", "告诉助手要改哪些设置", "<要求>", careful=True),
        command("workflow-authoring", "把常做的事写成工作流程", "[任务]"),
    ),
    "codex": (
        BTW, DIFF, EXIT, GOAL, HOOKS, LOGOUT, RENAME, SKILLS, THEME,
        CD, CONFIG, FAST, FEEDBACK,
        command("agents", "打开助手管理中心", asks=True),
        command("app", "查看和管理连接的应用", asks=True, careful=True),
        command("approve", "允许重试一次最近被自动审核拒绝的操作", careful=True),
        command("daemon", "管理本机的后台服务", asks=True, careful=True),
        command("import", "从 Claude Code 导入配置、项目和近期会话", asks=True, careful=True),
        command("memories", "管理记忆的生成和使用方式", asks=True, careful=True),
        command("persistent", "开启持续工作模式", careful=True),
        command("presets", "运行或保存常用提示和命令", asks=True, careful=True),
        command("rc", "管理后台服务的远程控制", asks=True, careful=True),
        command("recap", "总结当前对话"),
        command("side", "另开一段旁支对话", "[问题]"),
        command("stop", "停止所有后台终端", careful=True),
        command("subagents", "在当前会话的子助手之间切换", asks=True),
        command("warnings", "查看保留的警告和诊断信息", asks=True),
        command("archive", "把当前会话移到归档", asks=True, careful=True),
        command("delete", "永久删除这段会话", asks=True, careful=True),
        command("experimental", "选择要试用的新功能", asks=True, careful=True),
        command("export", "把对话保存为 Markdown 文件", "[文件名]"),
        command("fork", "复制这段会话，试试另一种做法"),
        command("init", "为这个项目写一份 AGENTS.md", careful=True),
        command("mcp", "查看连接的工具和服务", "[verbose]", asks=True),
        command("new", "另开一段新对话", careful=True),
        command("plugins", "浏览和管理插件", asks=True, careful=True),
        command("ps", "查看后台运行的命令", asks=True),
        command("pwd", "查看当前工作文件夹"),
        command("worktree", "在独立的工作目录里继续", asks=True),
    ),
    "agy": (
        BTW, CONFIG, DIFF, EXIT, FORK, HELP, HOOKS, LOGOUT, MCP, PLUGIN,
        RENAME, REWIND, SKILLS, TASKS, THEME,
        command("add-dir", "把另一个文件夹加入工作区", "<文件夹>", careful=True),
        command("agents", "查看和管理子助手", asks=True),
        CHANGELOG, FEEDBACK, GOAL,
        command("agy-customizations", "了解如何自定义 Antigravity", "[问题]"),
        command("antigravity-guide", "查阅 Antigravity 的使用说明", "[问题]"),
        command("artifact", "查看和审阅生成的文件", asks=True),
        command("boost", "让多个助手协作处理复杂任务", "<任务>", careful=True),
        command("browser", "让浏览器助手处理网页任务", "<任务>", careful=True),
        command("credits", "查看剩余额度", asks=True),
        command("learn", "从最近的工作中整理可复用的经验", careful=True),
        command("open", "查看打开或修改过的文件", "[文件]", asks=True),
        command("projects", "查看和切换项目", asks=True),
        command("thinking", "切换思考过程的显示方式", asks=True, careful=True),
    ),
}
