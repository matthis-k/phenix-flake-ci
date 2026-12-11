"""Small schema-61 fixtures for the public API projection."""
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location("api", Path(__file__).with_name("public-api-evidence.py"))
api = importlib.util.module_from_spec(spec)
spec.loader.exec_module(api)


def item(name, inner, visibility="public", line=3):
    return {"name": name, "crate_id": 0, "visibility": visibility, "inner": inner,
            "span": {"filename": "src/lib.rs", "begin": [line, 1]}}


def fixture(ids=(0, 1, 2, 3)):
    root, entry, private, foreign = ids
    ty = {"resolved_path": {"id": foreign}}
    sig = {"inputs": [["selected", {"borrowed_ref": {"type": ty}}]], "output": ty}
    return {
        "format_version": 61, "root": root, "includes_private": False,
        "target": {"triple": "x86_64-unknown-linux-gnu",
                   "target_features": [{"name": "sse2", "globally_enabled": True}]},
        "index": {
            str(root): item("example", {"module": {"items": [entry, private]}}),
            str(entry): item("open", {"function": {"sig": sig}}),
            str(private): item("hidden", {"function": {"sig": sig}}, "crate"),
        },
        "paths": {
            str(entry): {"crate_id": 0, "path": ["example", "open"]},
            str(private): {"crate_id": 0, "path": ["example", "hidden"]},
            str(foreign): {"crate_id": 1, "path": ["other", "Tool"]},
        },
    }


class PublicApi(unittest.TestCase):
    def test_scoped_roles_and_private_control(self):
        graph, locations = api.capture(fixture(), "default")
        self.assertEqual(graph["items"], [{"item": "example::open", "kind": "function", "types": [
            {"position": "argument 1", "type": "other::Tool"},
            {"position": "return", "type": "other::Tool"}], "typeShapes": [
                {"position": "argument 1", "shape": "&other::Tool"},
                {"position": "return", "shape": "other::Tool"}]}])
        self.assertEqual(locations, {"example::open": {"path": "src/lib.rs", "line": 3}})

    def test_ignores_docs_line_numbers_and_compiler_ids(self):
        a, spans_a = api.capture(fixture(), "default")
        modified = fixture((9, 23, 24, 31))
        modified["index"]["23"]["docs"] = "changed"
        modified["index"]["23"]["span"]["begin"][0] = 18
        b, spans_b = api.capture(modified, "default")
        self.assertEqual(a, b)
        self.assertNotEqual(spans_a, spans_b)

    def test_diff_on_return_even_when_argument_already_names_type(self):
        source = fixture()
        source["index"]["1"]["inner"]["function"]["sig"]["output"] = None
        a, spans = api.capture(source, "default")
        b, spans_b = api.capture(fixture(), "default")
        [change] = api.compare(a, b)
        self.assertEqual(len(change["before"]), 1)
        self.assertEqual(change["after"][-1], {"position": "return", "type": "other::Tool"})
        self.assertIn("src/lib.rs:3", api.review(a, b, spans, spans_b))

    def test_unreachable_and_missing_are_distinct(self):
        source = fixture()
        del source["paths"]["3"]
        source["index"]["4"] = item("method", source["index"]["1"]["inner"])
        source["paths"]["4"] = {"crate_id": 0, "path": ["example", "method"]}
        result, _ = api.capture(source, "default")
        self.assertEqual(result["unresolved"], 2)
        self.assertEqual(result["items"], [{"item": "example::open", "kind": "function", "types": []}])

    def test_struct_field_record_and_tuple_slots(self):
        raw = fixture()
        raw["index"]["0"]["inner"]["module"]["items"].extend([4, 5])
        raw["index"]["4"] = item("State", {"struct": {"kind": {"plain": {"fields": [6, 8]}}}})
        raw["index"]["5"] = item("Pair", {"struct": {"kind": {"tuple": [None, 7]}}})
        raw["index"]["6"] = item("available", {"struct_field": {"primitive": "bool"}}, line=13)
        raw["index"]["7"] = item("1", {"struct_field": {"resolved_path": {"id": 3}}}, line=15)
        raw["index"]["8"] = item("cache", {"struct_field": {"primitive": "u64"}}, "crate")
        for idx, name in [(4, "State"), (5, "Pair")]:
            raw["paths"][str(idx)] = {"crate_id": 0, "path": ["example", name]}
        graph, locations = api.capture(raw, "default")
        fields = [x for x in graph["items"] if x["kind"] == "field"]
        self.assertEqual(fields, [
            {"item": "example::Pair::1", "kind": "field", "typeShape": "other::Tool", "types": [{"position": "field type", "type": "other::Tool"}]},
            {"item": "example::State::available", "kind": "field", "typeShape": "bool", "types": [{"position": "field type", "type": "bool"}]},
        ])
        self.assertEqual(locations["example::State::available"]["line"], 13)
        base, before_locations = api.capture(fixture(), "default")
        differences = api.compare(base, graph)
        self.assertEqual({x["kind"] for x in differences}, {"field"})
        self.assertIn("Added field", api.review(base, graph, before_locations, locations))

    def test_plain_field_primitive_change_is_visible(self):
        raw = fixture()
        raw["index"]["0"]["inner"]["module"]["items"].append(4)
        raw["index"]["4"] = item("State", {"struct": {"kind": {"plain": {"fields": [5]}}}})
        raw["index"]["5"] = item("limit", {"struct_field": {"primitive": "u32"}})
        raw["paths"]["4"] = {"crate_id": 0, "path": ["example", "State"]}
        a, _ = api.capture(raw, "default")
        raw["index"]["5"]["inner"]["struct_field"]["primitive"] = "u64"
        b, _ = api.capture(raw, "default")
        [change] = api.compare(a, b)
        self.assertEqual(change["before"], [{"position": "field type", "type": "u32"}])
        self.assertEqual(change["after"], [{"position": "field type", "type": "u64"}])

    def test_local_glob_reaches_public_field_of_reexported_private_module(self):
        raw = fixture()
        raw["index"]["0"]["inner"]["module"]["items"].extend([4, 8])
        raw["index"]["4"] = item("implementation", {"module": {"items": [5, 9]}}, "crate")
        raw["index"]["5"] = item("State", {"struct": {"kind": {"plain": {"fields": [6]}}}})
        raw["index"]["6"] = item("available", {"struct_field": {"primitive": "bool"}})
        raw["index"]["8"] = item(None, {"use": {"name": "implementation", "is_glob": True, "id": 4}})
        raw["index"]["9"] = item(None, {"use": {"name": "example", "is_glob": True, "id": 0}})
        raw["paths"]["5"] = {"crate_id": 0, "path": ["example", "implementation", "State"], "kind": "struct"}
        graph, _ = api.capture(raw, "default")
        self.assertIn("example::implementation::State::available", {x["item"] for x in graph["items"]})

        # An explicit export shadows an otherwise matching glob in the same namespace.
        raw["index"]["0"]["inner"]["module"]["items"].append(10)
        raw["index"]["10"] = item(None, {"use": {"name": "State", "is_glob": False, "id": 11}})
        raw["paths"]["11"] = {"crate_id": 1, "path": ["foreign", "State"], "kind": "struct"}
        shadowed, _ = api.capture(raw, "default")
        self.assertNotIn("example::implementation::State::available", {x["item"] for x in shadowed["items"]})

    def test_field_shape_detects_nesting_even_with_same_named_types(self):
        # Relationship set is the same; the actual type nesting is not.
        paths = {"7": {"path": ["example", "Option"]}, "9": {"path": ["example", "Vec"]}}
        def applied(ident, child):
            return {"resolved_path": {"id": ident, "args": {
                "angle_bracketed": {"args": [{"type": child}], "constraints": []}}}}
        primitive = {"primitive": "bool"}
        a, b = applied(7, applied(9, primitive)), applied(9, applied(7, primitive))
        self.assertEqual(set(api.type_references(a)), set(api.type_references(b)))
        self.assertEqual(api.field_shape(a, paths), "example::Option<example::Vec<bool>>")
        self.assertEqual(api.field_shape(b, paths), "example::Vec<example::Option<bool>>")
        self.assertIsNone(api.field_shape({"dyn_trait": {}}, paths))

    def test_function_shape_diff_with_identical_relationships(self):
        raw = fixture()
        raw["paths"].update({"7": {"path": ["core", "Option"]},
                             "9": {"path": ["alloc", "Vec"]}})
        def applied(ident, child):
            return {"resolved_path": {"id": ident, "args": {
                "angle_bracketed": {"args": [{"type": child}], "constraints": []}}}}
        primitive = {"primitive": "bool"}
        a_type = applied(7, applied(9, primitive))
        b_type = applied(9, applied(7, primitive))
        sig = raw["index"]["1"]["inner"]["function"]["sig"]
        for position in ("argument", "return"):
            with self.subTest(position=position):
                sig["inputs"][0][1] = a_type
                sig["output"] = a_type
                a, a_locations = api.capture(raw, "default")
                if position == "argument":
                    sig["inputs"][0][1] = b_type
                else:
                    sig["output"] = b_type
                b, b_locations = api.capture(raw, "default")
                [change] = api.compare(a, b)
                self.assertEqual(change["before"], change["after"])
                self.assertNotEqual(change["functionShapes"]["before"],
                                    change["functionShapes"]["after"])
                review = api.review(a, b, a_locations, b_locations)
                self.assertIn("core::Option<alloc::Vec<bool>>", review)
                self.assertIn("alloc::Vec<core::Option<bool>>", review)

    def test_unknown_function_shape_is_not_invented(self):
        raw = fixture()
        sig = raw["index"]["1"]["inner"]["function"]["sig"]
        sig["inputs"][0][1] = {"dyn_trait": {}}
        sig["output"] = None
        graph, _ = api.capture(raw, "default")
        self.assertEqual(graph["items"][0]["typeShapes"], [
            {"position": "return", "shape": "()"}])

    def test_trait_functions_inherit_visibility_from_reachable_trait(self):
        raw = fixture()
        raw["index"]["0"]["inner"]["module"]["items"].extend([4, 6])
        signature = {"sig": {"inputs": [], "output": {"resolved_path": {"id": 3}}}}
        raw["index"]["4"] = item("Provider", {"trait": {"items": [5]}})
        raw["index"]["5"] = item("get", {"function": signature}, "default", line=20)
        raw["index"]["6"] = item("Hidden", {"trait": {"items": [7]}}, "crate")
        raw["index"]["7"] = item("get", {"function": signature}, "default")
        raw["paths"].update({"4": {"crate_id": 0, "path": ["example", "Provider"]},
                             "6": {"crate_id": 0, "path": ["example", "Hidden"]}})
        graph, locations = api.capture(raw, "default")
        methods = [x for x in graph["items"] if x["kind"] == "trait function"]
        self.assertEqual(methods, [{"item": "example::Provider::get", "kind": "trait function",
                                    "types": [{"position": "return", "type": "other::Tool"}],
                                    "typeShapes": [{"position": "return", "shape": "other::Tool"}]}])
        self.assertEqual(locations["example::Provider::get"]["line"], 20)
        raw["index"]["5"]["inner"]["function"] = {"sig": {"inputs": [], "output": None}}
        changed, new_locations = api.capture(raw, "default")
        [change] = api.compare(graph, changed)
        self.assertEqual(change["item"], "example::Provider::get")
        self.assertEqual(change["functionShapes"]["after"], [{"position": "return", "shape": "()"}])
        self.assertIn("src/lib.rs:20", api.review(graph, changed, locations, new_locations))

    def test_enum_payloads_and_empty_variants(self):
        raw = fixture()
        raw["index"]["0"]["inner"]["module"]["items"].append(4)
        raw["paths"]["4"] = {"crate_id": 0, "path": ["example", "Event"]}
        raw["index"].update({
            "4": item("Event", {"enum": {"variants": [5, 6, 8]}}),
            "5": item("Empty", {"variant": {"kind": "plain"}}, "default"),
            "6": item("Tuple", {"variant": {"kind": {"tuple": [None, 7]}}}, "default"),
            "7": item("1", {"struct_field": {"resolved_path": {"id": 3}}}, "default"),
            "8": item("Record", {"variant": {"kind": {"struct": {"fields": [9]}}}}, "default"),
            "9": item("value", {"struct_field": {"primitive": "u32"}}, "default"),
        })
        a, locations = api.capture(raw, "default")
        variants = [x["item"] for x in a["items"] if x["kind"] == "variant"]
        self.assertEqual(variants, ["example::Event::Empty", "example::Event::Record", "example::Event::Tuple"])
        fields = [x for x in a["items"] if x["kind"] == "field"]
        self.assertEqual([(x["item"], x["typeShape"]) for x in fields],
                         [("example::Event::Record::value", "u32"),
                          ("example::Event::Tuple::1", "other::Tool")])
        raw["index"]["9"]["inner"]["struct_field"] = {"primitive": "u64"}
        b, new_locations = api.capture(raw, "default")
        [change] = api.compare(a, b)
        self.assertEqual(change["item"], "example::Event::Record::value")
        self.assertEqual(change["fieldShape"], {"before": "u32", "after": "u64"})
        self.assertIn("Changed field", api.review(a, b, locations, new_locations))
        raw["index"]["4"]["inner"]["enum"]["variants"].remove(5)
        without_empty, _ = api.capture(raw, "default")
        [removed] = api.compare(b, without_empty)
        self.assertEqual((removed["item"], removed["change"]),
                         ("example::Event::Empty", "removed"))

    def test_inherent_functions_preserve_specialized_impl_identity(self):
        raw = fixture()
        raw["index"]["0"]["inner"]["module"]["items"].append(4)
        raw["paths"]["4"] = {"crate_id": 0, "path": ["example", "State"]}
        raw["index"]["4"] = item("State", {"struct": {"kind": "unit", "impls": [5, 6, 7, 8]}})
        def implementation(ty, children, trait=None):
            return item(None, {"impl": {
                "for": {"resolved_path": {"id": 4, "args": {"angle_bracketed": {
                    "args": [ty], "constraints": []}}}},
                "trait": trait, "is_synthetic": False, "blanket_impl": None, "items": children,
            }}, "default")
        raw["index"].update({
            "5": implementation({"type": {"primitive": "u32"}}, [9, 10]),
            "6": implementation({"type": {"primitive": "u64"}}, [11]),
            "7": implementation({"type": {"primitive": "u32"}}, [12], {"id": 3}),
            "8": implementation({"const": {"expr": "42"}}, [13]),
        })
        def function(name, visibility="public"):
            return item(name, {"function": {"sig": {"inputs": [], "output": {"primitive": "bool"}}}}, visibility)
        raw["index"].update({"9": function("get"), "10": function("private", "crate"),
                             "11": function("get"), "12": function("trait_only"),
                             "13": function("unsupported")})
        a, locations = api.capture(raw, "default")
        methods = [x["item"] for x in a["items"] if x["kind"] == "inherent function"]
        self.assertEqual(methods, ["<example::State<u32>>::get", "<example::State<u64>>::get"])
        self.assertEqual(a["coverage"]["unsupportedInherentTargets"], 1)
        raw["index"]["11"]["inner"]["function"]["sig"]["output"] = {"primitive": "u64"}
        b, new_locations = api.capture(raw, "default")
        [change] = api.compare(a, b)
        self.assertEqual(change["item"], "<example::State<u64>>::get")
        self.assertIn("unsupported impl target shapes: 1 → 1", api.review(a, b, locations, new_locations))

    def test_location_must_remain_inside_source_tree(self):
        raw = fixture()
        for filename in ("/tmp/private/src.rs", "../other/src.rs"):
            raw["index"]["1"]["span"]["filename"] = filename
            graph, witnesses = api.capture(raw, "default")
            self.assertIn("example::open", [item["item"] for item in graph["items"]])
            self.assertNotIn("example::open", witnesses)

    def test_mixed_profiles_and_unrecognized_schema_rejected(self):
        a, _ = api.capture(fixture(), "default")
        b, _ = api.capture(fixture(), "all")
        with self.assertRaisesRegex(ValueError, "mismatched scope"):
            api.compare(a, b)
        source = fixture()
        source["format_version"] = 62
        with self.assertRaisesRegex(ValueError, "unsupported rustdoc JSON format"):
            api.capture(source, "default")
        source = fixture()
        source["includes_private"] = True
        with self.assertRaisesRegex(ValueError, "public-only"):
            api.capture(source, "default")


if __name__ == "__main__":
    unittest.main()
