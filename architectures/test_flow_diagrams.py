"""Offline source and topology contracts for the two generated flow diagrams."""

import ast
import html
import unittest
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path

import _build_flow_diagrams as diagrams


ROOT = Path(__file__).resolve().parent.parent


def style(cell):
    return dict(item.split("=", 1) for item in cell.get("style", "").split(";") if "=" in item)


class FlowDiagramTests(unittest.TestCase):
    def setUp(self):
        self.models = {
            solution: ET.fromstring(diagrams.build(solution))
            for solution in diagrams.SPEC
        }

    def test_generated_sources_are_current_and_bom_free(self):
        for solution, number in (("travel", "11"), ("shopping", "12")):
            with self.subTest(solution=solution):
                data = (diagrams.DRAWIO / f"{number}-flow-{solution}.drawio").read_bytes()
                self.assertTrue(data.startswith(b"<?xml"))
                self.assertEqual(data.decode("utf-8"), diagrams.build(solution))

    def test_cell_references_bounds_and_fanned_edges(self):
        for solution, root in self.models.items():
            with self.subTest(solution=solution):
                cells = list(root.iter("mxCell"))
                by_id = {cell.get("id"): cell for cell in cells}
                self.assertEqual(len(cells), len(by_id))
                outgoing = defaultdict(list)
                for cell in cells:
                    if cell.get("parent"):
                        self.assertIn(cell.get("parent"), by_id)
                    if cell.get("edge") == "1":
                        self.assertIn(cell.get("source"), by_id)
                        self.assertIn(cell.get("target"), by_id)
                        outgoing[cell.get("source")].append(cell)
                    elif cell.get("vertex") == "1":
                        geometry = cell.find("mxGeometry")
                        x, y, width, height = (
                            float(geometry.get(key)) for key in ("x", "y", "width", "height")
                        )
                        self.assertGreaterEqual(x, 0)
                        self.assertGreaterEqual(y, 0)
                        self.assertLessEqual(x + width, diagrams.W)
                        self.assertLessEqual(y + height, diagrams.H)
                for edges in outgoing.values():
                    if len(edges) < 2:
                        continue
                    labels = [edge.get("value") for edge in edges]
                    self.assertEqual(len(labels), len(set(labels)), labels)
                fan = [by_id[f"delegate_{role}"] for role, *_ in diagrams.SPEC[solution]["specialists"]]
                anchors = sorted(float(style(edge)["exitX"]) for edge in fan)
                self.assertTrue(all(b - a >= 0.15 for a, b in zip(anchors, anchors[1:])))
                self.assertTrue(all(edge.find(".//Array[@as='points']") is not None for edge in fan))

    def test_two_runtimes_and_authoritative_confirmation(self):
        for solution, root in self.models.items():
            with self.subTest(solution=solution):
                cells = {cell.get("id"): cell for cell in root.iter("mxCell")}
                edges = {
                    (cell.get("source"), cell.get("target"))
                    for cell in cells.values() if cell.get("edge") == "1"
                }
                self.assertNotIn(("api", "host"), edges)
                self.assertNotIn(("host", "api"), edges)
                for name in ("api_instance", "host_instance"):
                    self.assertEqual(style(cells[name])["endArrow"], "none")
                    self.assertEqual(style(cells[name])["dashPattern"], "1 4")
                for pair in (
                    ("scope", "route"), ("route", "coordinator"), ("action", "domain"),
                    ("coordinator", "synthesis"), ("coordinator", "tool_bus"),
                    ("domain", "commit"), ("domain", "reuse"), ("commit", "reuse"),
                    ("synthesis", "final"), ("final", "result"), ("final", "halt"),
                    ("halt", "result"), ("evidence", "final"),
                ):
                    self.assertIn(pair, edges)
                self.assertFalse(any(source.startswith("g") and source[1:].isdigit()
                                     or target.startswith("g") and target[1:].isdigit()
                                     for source, target in edges))
                self.assertNotEqual(style(cells["action"])["dashed"], "1")
                for name in ("reuse", "final", "guard_mode"):
                    self.assertEqual(style(cells[name])["dashed"], "1")
                labels = "\n".join(html.unescape(cell.get("value", "")) for cell in cells.values())
                for required in (
                    "Microsoft-Decision-1", "AC_MODEL_DEPLOYMENT", "choice", "score", "noul",
                    "off (default)", "LATER turn", "single-use", "not authorization",
                    "OFF in candidates", "NOT deployed", "2026-10-17", "2026-10-20",
                    "No automatic retry/replay", "no rollback", "same-turn domain tool results",
                ):
                    self.assertIn(required, labels)
                # A deployment name is an estate detail; the model name is not.
                self.assertNotRegex(labels, r"\b[a-z0-9-]+-decision-?1(-dz)?\b")

    def test_specialists_and_tool_counts_match_source(self):
        for solution, spec in diagrams.SPEC.items():
            with self.subTest(solution=solution):
                package = ROOT / f"{solution}-concierge" / "src" / f"{solution}_concierge"
                tree = ast.parse((package / "orchestration.py").read_text(encoding="utf-8"))
                assignment = next(
                    node for node in tree.body
                    if isinstance(node, ast.Assign)
                    and any(isinstance(target, ast.Name) and target.id == "SPECIALISTS" for target in node.targets)
                )
                actual = {
                    ast.literal_eval(call.args[0]): ast.literal_eval(call.args[2].args[0])
                    for call in assignment.value.elts
                }
                expected = {role: count for role, _, count, _ in spec["specialists"]}
                self.assertEqual({role: len(tools) for role, tools in actual.items()}, expected)
                registered = set()
                decorator_name = "travel_tool" if solution == "travel" else "shop_tool"
                for path in (package / "tools").glob("*.py"):
                    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
                        if isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)) and any(
                            isinstance(decorator, ast.Call)
                            and isinstance(decorator.func, ast.Name)
                            and decorator.func.id == decorator_name
                            for decorator in node.decorator_list
                        ):
                            registered.add(node.name)
                preferences = {"recall_preferences", "remember_preference", "forget_preference"}
                assigned = set.union(preferences, *actual.values())
                self.assertEqual(registered, assigned)
                self.assertEqual(len(registered), spec["n_tools"])
                self.assertEqual(sum(expected.values()) + len(preferences), spec["n_tools"])


if __name__ == "__main__":
    unittest.main()
