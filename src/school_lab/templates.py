def template_ranges(source_code: str, template: str) -> tuple[tuple[int, int], ...]:
    if not template.strip():
        return ()

    lines = source_code.splitlines()
    template_lines = template.splitlines()
    result = []

    for i in range(len(lines) - len(template_lines) + 1):
        if lines[i : i + len(template_lines)] == template_lines:
            result.append((i + 1, i + len(template_lines)))

    return tuple(result)


def template_line_numbers(code: str, template: str) -> frozenset[int]:
    result: set[int] = set()
    for start, end in template_ranges(code, template):
        result.update(range(start, end + 1))
    return frozenset(result)
