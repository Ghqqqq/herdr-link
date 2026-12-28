"""Exercise only modules in the packaged desk, on invented data and a private HOME."""
from contextlib import redirect_stdout
from io import StringIO
import os
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from home import healthy_screen
from probe import require


def main(folder):
    require(sys.flags.isolated and sys.dont_write_bytecode, "请用 python3 -I -B 验证首页。")
    sys.path.insert(0, str(folder))
    import desk
    import bridge_client
    import sky

    for name in ("desk", "sky", "asks", "frame", "layout", bridge_client.__name__):
        require(Path(sys.modules[name].__file__).resolve().parent == folder, "首页引用了打包目录之外的模块。")
    require(sky._file.resolve() == folder / "assets/scene.json", "首页未使用随附图像。")
    model = desk.Desk()
    model.s = {"panes": [], "workspaces": [], "tabs": []}
    model.live = True
    for size in ((160, 44), (132, 40), (100, 30), (80, 24), (60, 20)):
        model.last = None
        with patch.object(os, "get_terminal_size", return_value=os.terminal_size(size)), redirect_stdout(StringIO()) as out:
            model.draw()
        view = "\n".join(model.page.text())
        require(out.getvalue() and model.page.sky and "还没有会话" in view and healthy_screen(view, True),
                "打包后的首页或场景未能正常绘制。")
    print("打包首页已独立加载并绘制，包含场景和五种窗口尺寸。")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
