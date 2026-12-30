"""Generate a local API catalogue without starting services, signing in or storing examples."""
import argparse
from collections import defaultdict

from backend.platform.settings import ROOT


def render(schema):
    groups = defaultdict(list)
    count = 0
    tick = chr(96)
    for path, actions in sorted(schema["paths"].items()):
        for method, spec in sorted(actions.items()):
            if method not in {"get","post","put","patch","delete","head","options"}:
                continue
            count += 1
            tag = (spec.get("tags") or ["其他"])[0]
            description = spec.get("summary", "").replace("|", r"\|").replace("\n"," ")
            groups[tag].append(f"| {method.upper()} | {tick}{path}{tick} | {description} |")
    lines = ["# 工作台 API 索引", "",
             f"常规模式的 OpenAPI 声明包含 {len(schema['paths'])} 个路径和 {count} 个 HTTP 操作。"
             "该索引从应用生成，不含任何用户数据或访问令牌。", "",
             "在本机运行独立服务后，可在 [Swagger UI](http://127.0.0.1:18080/docs) 查看参数模型，"
             "也可读取 [OpenAPI JSON](http://127.0.0.1:18080/openapi.json)。"
             "受保护接口需要登录并满足项目和岗位权限，详见[权限矩阵](PERMISSIONS.md)。"
             "请勿把个人访问令牌放入 URL、截图或工单。", "",
             "## 建议阅读顺序", "",
             "1. 登录后查询本人的项目范围。", "2. 通过巡检接口创建批次、二次确认发起，并查询状态。",
             "3. 从报告读取已核对的条款快照。资料管理员可在知识库按项目试查。",
             "4. 通过数字员工的会话接口提交带唯一请求标识的问题，按请求标识恢复结果。",
             "5. 依次查看清单、工单、整改反馈和审核记录。", "",
             "此文件由 "+tick+"python -m tools.api_index"+tick+" 生成。演示专用的角色入口不会挂载到普通服务。", ""]
    for name, rows in sorted(groups.items()):
        lines.extend(["## " + name, "", "| 方法 | 路径 | 操作 |", "| --- | --- | --- |", *rows,""])
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    from main import app
    target = ROOT / "docs" / "api.md"
    content = render(app.openapi())
    if args.check:
        if target.read_text(encoding="utf-8") != content:
            raise SystemExit("API 索引需要更新，请运行 python -m tools.api_index。")
    else:
        target.write_text(content, encoding="utf-8", newline="\n")
    print("API catalogue OK")


if __name__ == "__main__":
    main()
