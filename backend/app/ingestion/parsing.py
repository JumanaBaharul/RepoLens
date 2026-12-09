import ast
import json
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import PurePosixPath

LANGUAGES = {
    ".py": "python",
    ".pyi": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".md": "markdown",
    ".mdx": "markdown",
    ".rst": "restructuredtext",
    ".json": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".css": "css",
    ".html": "html",
    ".sh": "shell",
    ".ps1": "powershell",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".cs": "csharp",
    ".sql": "sql",
    ".xml": "xml",
}
METHODS = {"get", "post", "put", "patch", "delete", "options", "head", "all", "route", "api_route"}
IDENTIFIER = re.compile(r"[A-Za-z_$][\w$]{0,79}")


@dataclass(frozen=True)
class Symbol:
    name: str
    kind: str
    start_line: int
    end_line: int


@dataclass
class Analysis:
    language: str
    parser: str = "lines"
    symbols: list[Symbol] = field(default_factory=list)
    imports: set[str] = field(default_factory=set)
    routes: list[dict] = field(default_factory=list)
    dependencies: set[str] = field(default_factory=set)


def add_route(result: Analysis, method: str, path: str, line: int) -> None:
    if path.startswith("/") and len(path) <= 512 and len(result.routes) < 500:
        result.routes.append({"method": method.upper(), "path": path, "line": line})


def python_analysis(result: Analysis, source: str) -> None:
    tree = ast.parse(source)
    result.parser = "ast"
    stack = [(tree, ())]
    while stack:
        node, parents = stack.pop()
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            kind = (
                "class"
                if isinstance(node, ast.ClassDef)
                else ("method" if parents and parents[-1][1] == "class" else "function")
            )
            start = min([node.lineno, *(decorator.lineno for decorator in node.decorator_list)])
            parents = (*parents, (node.name, kind))
            name = ".".join(part for part, _ in parents)[-240:]
            result.symbols.append(Symbol(name, kind, start, node.end_lineno or node.lineno))
            for decorator in node.decorator_list:
                if (
                    isinstance(decorator, ast.Call)
                    and isinstance(decorator.func, ast.Attribute)
                    and isinstance(decorator.func.value, ast.Name | ast.Attribute)
                    and decorator.func.attr in METHODS
                    and decorator.args
                    and isinstance(decorator.args[0], ast.Constant)
                    and isinstance(decorator.args[0].value, str)
                ):
                    method = decorator.func.attr
                    if method in {"route", "api_route"}:
                        declared = next(
                            (kw.value for kw in decorator.keywords if kw.arg == "methods"), None
                        )
                        if isinstance(declared, ast.List | ast.Tuple):
                            for item in declared.elts:
                                if isinstance(item, ast.Constant) and isinstance(item.value, str):
                                    if item.value.lower() in METHODS:
                                        add_route(
                                            result,
                                            item.value,
                                            decorator.args[0].value,
                                            decorator.lineno,
                                        )
                            continue
                    add_route(result, method, decorator.args[0].value, decorator.lineno)
        elif isinstance(node, ast.Import):
            result.imports.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            prefix = "." * node.level + (node.module or "")
            if prefix:
                result.imports.add(prefix)
            for alias in node.names:
                result.imports.add(f"{prefix}{'' if prefix.endswith('.') else '.'}{alias.name}")
        stack.extend((child, parents) for child in reversed(list(ast.iter_child_nodes(node))))


def javascript_analysis(result: Analysis, path: str, source: str) -> None:
    import tree_sitter_javascript as javascript
    import tree_sitter_typescript as typescript
    from tree_sitter import Language, Parser

    grammar = (
        javascript.language()
        if result.language == "javascript"
        else typescript.language_tsx()
        if path.endswith(".tsx")
        else typescript.language_typescript()
    )
    data = source.encode()
    tree = Parser(Language(grammar)).parse(data)
    if tree.root_node.has_error:
        return
    result.parser = "tree-sitter"

    def text(node) -> str:
        return data[node.start_byte : node.end_byte].decode() if node else ""

    callable_values = {"arrow_function", "function_expression", "generator_function"}
    stack = [(tree.root_node, "")]
    while stack:
        node, parent = stack.pop()
        kind = {
            "class_declaration": "class",
            "abstract_class_declaration": "class",
            "function_declaration": "function",
            "generator_function_declaration": "function",
            "method_definition": "method",
        }.get(node.type)
        name_node = node.child_by_field_name("name")
        if node.type in {"variable_declarator", "assignment_expression"}:
            assignment = node.type == "assignment_expression"
            value = node.child_by_field_name("right" if assignment else "value")
            if value and value.type in callable_values:
                kind = "function"
                if assignment:
                    name_node = node.child_by_field_name("left")
        name = text(name_node) if kind else ""
        if node.type == "assignment_expression" and not re.fullmatch(r"[\w$]+(?:\.[\w$]+)*", name):
            name = ""
        if name:
            qualified = (f"{parent}.{name}" if parent else name)[-240:]
            outer = node
            if outer.parent and outer.parent.type in {
                "lexical_declaration",
                "variable_declaration",
            }:
                outer = outer.parent
            if outer.parent and outer.parent.type == "export_statement":
                outer = outer.parent
            result.symbols.append(
                Symbol(
                    qualified,
                    kind,
                    outer.start_point.row + 1,
                    max(
                        outer.start_point.row + 1,
                        outer.end_point.row + int(outer.end_point.column > 0),
                    ),
                )
            )
            parent = qualified
        if node.type in {"import_statement", "export_statement"}:
            target = text(node.child_by_field_name("source"))
            if target:
                result.imports.add(target[1:-1])
        if node.type == "call_expression":
            function = node.child_by_field_name("function")
            args = node.child_by_field_name("arguments")
            first = args.named_children[0] if args and args.named_children else None
            if first and first.type == "string":
                literal = text(first)[1:-1]
                if text(function) in {"require", "import"}:
                    result.imports.add(literal)
                if function and function.type == "member_expression":
                    method = text(function.child_by_field_name("property"))
                    receiver = text(function.child_by_field_name("object"))
                    if method in METHODS and receiver.rsplit(".", 1)[-1] in {
                        "app",
                        "router",
                        "server",
                        "fastify",
                    }:
                        add_route(result, method, literal, node.start_point.row + 1)
        stack.extend((child, parent) for child in reversed(node.named_children))


def declared_dependencies(path: str, source: str) -> set[str]:
    name = PurePosixPath(path).name.lower()
    declarations = []
    try:
        if name == "package.json":
            manifest = json.loads(source)
            for group in (
                "dependencies",
                "devDependencies",
                "peerDependencies",
                "optionalDependencies",
            ):
                if isinstance(manifest.get(group), dict):
                    declarations.extend(manifest[group])
        elif name == "pyproject.toml":
            project = tomllib.loads(source).get("project", {})
            declarations.extend(project.get("dependencies", []))
            for group in project.get("optional-dependencies", {}).values():
                declarations.extend(group)
        elif name.startswith("requirements") and name.endswith(".txt"):
            declarations.extend(line.strip() for line in source.splitlines())
    except (ValueError, AttributeError, TypeError, RecursionError):
        return set()
    return {
        match[0]
        for item in declarations
        if isinstance(item, str)
        and (match := re.match(r"(?:@[A-Za-z0-9_.-]+/)?[A-Za-z0-9_][A-Za-z0-9_.-]{0,119}", item))
    }


def analyze(path: str, source: str) -> Analysis:
    language = LANGUAGES.get(PurePosixPath(path).suffix.lower(), "text")
    result = Analysis(language)
    try:
        if language == "python":
            python_analysis(result, source)
        elif language in {"javascript", "typescript"}:
            javascript_analysis(result, path.lower(), source)
        elif language in {"markdown", "restructuredtext"}:
            headings = []
            for number, line in enumerate(source.split("\n"), 1):
                heading = re.match(r"^\s{0,3}#{1,6}\s+(.{1,180})", line)
                if heading:
                    headings.append((number, heading[1].strip()))
            lines = source.count("\n") + int(not source.endswith("\n"))
            result.symbols.extend(
                Symbol(
                    title,
                    "heading",
                    start,
                    headings[i + 1][0] - 1 if i + 1 < len(headings) else lines,
                )
                for i, (start, title) in enumerate(headings)
            )
            result.parser = "headings"
    except (SyntaxError, ValueError, RecursionError):
        result = Analysis(language)
    result.dependencies = declared_dependencies(path, source)
    return result
