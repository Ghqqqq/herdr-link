"""Sanitised startup screens, with the styled rows sent by pane.read."""
import textwrap

RESET = "\x1b[0m"
BOLD = "\x1b[1m"
DIM = "\x1b[2m"
GOLD = "\x1b[38;2;255;193;7m"
BLUE = "\x1b[38;2;177;185;249m"
INVERSE = BOLD + "\x1b[7m"


def trust_screen(agent, folder="/Users/me/work/app", *, root="", home=False, width=120, selected=1):
    def paragraph(text, indent=""):
        return textwrap.fill(text, width - 1, initial_indent=indent, subsequent_indent=indent,
                             break_on_hyphens=False)

    def path(value, indent, style=BOLD):
        n = width - 1 - len(indent)
        return "\n".join(indent + style + value[i:i+n] + RESET for i in range(0, len(value), n))

    def choices(mark, indent, first, second):
        focus = INVERSE if agent == "codex" else BLUE
        return "\n".join(indent + (focus + mark + " " + label + RESET if i == selected else "  " + label)
                         for i, label in enumerate([first, second], 1))

    if agent == "claude":
        scope = "repository" if root else "folder"
        warning = paragraph("This is your home folder, so Yes lasts for this session only.", " ") + "\n" if home else ""
        warning += paragraph("Files here can run code without asking. Learn more: https://code.claude.com/docs/en/permissions", " ")
        return "\n\n".join(["\n\uf07c  ~/work/app\n❯ claude --dangerously-skip-permissions",
                            GOLD + "─" * (width - 1) + RESET + "\n " + BOLD + GOLD + "Trust this " + scope + "?" + RESET,
                            path(root or folder, " "), warning,
                            choices("❯", " ", "No, exit", "Yes, I trust this " + scope),
                            " " + DIM + "enter to confirm · esc to cancel" + RESET])
    if agent == "codex":
        heading = "\n" + BOLD + "  Folder access" + RESET + "\n" + path(folder, "  ", DIM)
        if root:
            heading += "\n\n" + paragraph("Note: You’re in a subdirectory of a Git project. Trusting will apply to the repository root:", "  ")
            heading += "\n" + path(root, "  ", DIM)
        return "\n\n".join([heading,
                            paragraph("Trust this folder? Codex can read, edit, and run files here, subject to your permission settings. "
                                      "Folder settings can run code automatically, even without a model request. "
                                      "Continue only if you trust these files. Your trust decision will be saved.", "  "),
                            choices("›", "", "1. Trust and continue", "2. Back to Agent Command Center"),
                            paragraph("enter continue · esc back · ⌃c quit", "  ")])
    assert agent == "agy"
    return "\n\n".join([BOLD + GOLD + "Accessing workspace:" + RESET, path(folder, ""),
                        paragraph("Do you trust the contents of this project?"),
                        paragraph("Antigravity CLI requires permission to read, edit, and execute files here."),
                        choices(">", "", "Yes, I trust this folder", "No, exit"),
                        "  ↑/↓ Navigate · enter Confirm\n" + "auto · Gemini Neon · high".rjust(width - 1)])
