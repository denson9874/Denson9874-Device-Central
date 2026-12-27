#!/usr/bin/env python3
"""Offline unit tests for .agents/skills/expressive-os-platform-audit/scripts/check-boot-safety.py."""

import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_PATH = Path(__file__).resolve().with_name("check-boot-safety.py")


def load_module():
    spec = importlib.util.spec_from_file_location("check_boot_safety", SCRIPT_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["check_boot_safety"] = mod
    spec.loader.exec_module(mod)
    return mod


STUDIO_HOME_FIXTURE = """\
@file:OptIn(androidx.compose.material3.ExperimentalMaterial3ExpressiveApi::class)
package org.expressiveos.settings.studio

private class Section(
    val key: String,
    val title: Int,
)

@Composable
private fun HomeScreen() {
    Column {
        Row(Modifier.fillMaxWidth().height(300.dp)) {
            Column(Modifier.weight(1f)) {
                ThemesTile(modifier = Modifier.weight(1f))
                WallpaperTile(modifier = Modifier.weight(1f))
            }
        }
        Row(Modifier.fillMaxWidth().height(IntrinsicSize.Min)) {
            ColorsTile(modifier = Modifier.weight(1f).fillMaxHeight())
            FontsTile(modifier = Modifier.weight(1f).fillMaxHeight())
        }
        ClockStylesCard()
        Row(Modifier.fillMaxWidth().height(IntrinsicSize.Min)) {
            SectionTile(modifier = Modifier.weight(1f).fillMaxHeight())
        }
    }
}

@Composable private fun Dots(colors: List<Color>, outline: Color = MaterialTheme.colorScheme.outlineVariant) {
    Box {}
}
@Composable private fun ThemesTile(modifier: Modifier) { BoxWithConstraints { Dots(emptyList()) } }
@Composable private fun WallpaperTile(modifier: Modifier) { BoxWithConstraints(Modifier.height(56.dp)) { Text("") } }
@Composable private fun ColorsTile(modifier: Modifier) { Dots(emptyList()) }
@Composable private fun FontsTile(modifier: Modifier) { Text("Aa") }
@Composable private fun ClockStylesCard() { BoxWithConstraints(Modifier.size(60.dp)) { Text("12:00") } }
@Composable private fun SectionTile(modifier: Modifier) { Text("Section") }
"""


class TestCheckBootSafety(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = load_module()

    def setUp(self):
        self._td = tempfile.TemporaryDirectory(prefix="test-boot-safety-")
        self.td = Path(self._td.name)

    def tearDown(self):
        self._td.cleanup()

    def scan(self, name: str, code: str):
        p = self.td / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(code, encoding="utf-8")
        return self.mod.scan_file(p)

    def test_01_studio_home_sibling_intrinsic_clean_and_mutated_caught(self):
        self.assertEqual(self.scan("StudioHomeClean.kt", STUDIO_HOME_FIXTURE), [])
        broken = STUDIO_HOME_FIXTURE.replace(
            "ColorsTile(modifier = Modifier.weight(1f).fillMaxHeight())",
            "ThemesTile(modifier = Modifier.weight(1f).fillMaxHeight())",
        )
        v = self.scan("StudioHomeBroken.kt", broken)
        self.assertEqual(len(v), 1)
        self.assertEqual(v[0].rule, "COMPOSE_SUBCOMPOSE_UNDER_INTRINSIC_SIZE")
        self.assertIn("BoxWithConstraints", v[0].message)

    def test_02_compose_direct_and_transitive_intrinsic_caught(self):
        v = self.scan(
            "Crash.kt",
            """
            @Composable
            fun BadScreen() {
                Row(Modifier.fillMaxWidth().height(IntrinsicSize.Min)) {
                    HelperA()
                }
            }
            @Composable fun HelperA() { HelperB() }
            @Composable fun HelperB() { BoxWithConstraints { Text("") } }
            """,
        )
        self.assertEqual(len(v), 1)
        self.assertEqual(v[0].rule, "COMPOSE_SUBCOMPOSE_UNDER_INTRINSIC_SIZE")

    def test_03_compose_default_param_does_not_truncate_body(self):
        v = self.scan(
            "DefaultParam.kt",
            """
            @Composable
            fun CardWithDefault(
                title: String,
                modifier: Modifier = Modifier,
            ) {
                Row(modifier = modifier.height(IntrinsicSize.Min)) {
                    LazyColumn { item { Text(title) } }
                }
            }
            """,
        )
        self.assertEqual(len(v), 1)
        self.assertEqual(v[0].rule, "COMPOSE_SUBCOMPOSE_UNDER_INTRINSIC_SIZE")

    def test_04_compose_multiline_modifier_var_and_direct_widget(self):
        v1 = self.scan(
            "MultilineVarMod.kt",
            """
            @Composable fun UsingLongVar() {
                val rowMod = Modifier
                    .fillMaxWidth()
                    .padding(8.dp)
                    .heightIn(min = 148.dp)
                    .width(IntrinsicSize.Max)
                Row(rowMod) { HorizontalPager(state = s) {} }
            }
            """,
        )
        self.assertEqual(len(v1), 1)
        v2 = self.scan(
            "DirectWidget.kt",
            """
            fun bind(view: ComposeView) {
                view.setContent { LazyRow(modifier = Modifier.height(IntrinsicSize.Min)) {} }
            }
            """,
        )
        self.assertEqual(len(v2), 1)

    def test_05_compose_overloads_nested_generics_and_nested_annotations(self):
        v1 = self.scan(
            "Overloads.kt",
            """
            @Composable fun Tile(a: Int) { Text("$a") }
            @Composable fun Tile(a: String) { BoxWithConstraints { Text(a) } }
            @Composable fun Host() { Row(Modifier.height(IntrinsicSize.Min)) { Tile("x") } }
            """,
        )
        self.assertEqual(len(v1), 1)
        v2 = self.scan(
            "NestedGeneric.kt",
            """
            @Suppress(names = arrayOf("UNUSED"))
            @Composable
            fun <T : List<String>> ColumnScope.Wrapper(items: T, modifier: Modifier = Modifier) {
                PrimaryTabRow(selectedTabIndex = 0) {}
            }
            @Composable fun Screen() {
                Column(Modifier.width(IntrinsicSize.Min)) { Wrapper(listOf("a")) }
            }
            """,
        )
        self.assertEqual(len(v2), 1)

    def test_06_compose_wrapper_slot_lambda_propagation(self):
        v = self.scan(
            "WrapperSlot.kt",
            """
            @Composable
            fun IntrinsicRowCard(content: @Composable () -> Unit) {
                Row(Modifier.height(IntrinsicSize.Min)) {
                    content()
                }
            }
            @Composable
            fun Screen() {
                IntrinsicRowCard {
                    BoxWithConstraints { Text("boom") }
                }
            }
            """,
        )
        self.assertEqual(len(v), 1)
        self.assertEqual(v[0].rule, "COMPOSE_SUBCOMPOSE_UNDER_INTRINSIC_SIZE")

    def test_07_compose_named_content_lambda_and_direct_callee_modifier(self):
        v1 = self.scan(
            "NamedContent.kt",
            """
            @Composable fun Screen() {
                Row(modifier = Modifier.height(IntrinsicSize.Min), content = { BoxWithConstraints {} })
            }
            """,
        )
        self.assertEqual(len(v1), 1)
        v2 = self.scan(
            "PassedIntoCallee.kt",
            """
            @Composable fun ThemesTile(modifier: Modifier = Modifier) { BoxWithConstraints(modifier) {} }
            @Composable fun Screen() { ThemesTile(modifier = Modifier.height(IntrinsicSize.Min)) }
            """,
        )
        self.assertEqual(len(v2), 1)

    def test_08_bodyless_class_does_not_corrupt_init_tracking(self):
        v = self.scan(
            "Bodyless.kt",
            """
            private data class Event(val id: Int)

            class Controller(private val scope: CoroutineScope) {
                private data class InnerEvent(val tag: String)
                init {
                    scope.launch { state.value = 1 }
                }
                private val state = MutableStateFlow(0)
            }
            """,
        )
        self.assertEqual(len(v), 1)
        self.assertEqual(v[0].rule, "KOTLIN_INIT_BEFORE_PROPERTY")
        self.assertIn("state", v[0].message)

    def test_09_ctor_default_lambda_does_not_swallow_class_body(self):
        v = self.scan(
            "CtorDefaultLambda.kt",
            """
            class Controller(
                private val onDone: () -> Unit = {},
            ) {
                init {
                    println(state)
                }
                private val state = MutableStateFlow(0)
            }
            """,
        )
        self.assertEqual(len(v), 1)
        self.assertEqual(v[0].rule, "KOTLIN_INIT_BEFORE_PROPERTY")
        self.assertIn("state", v[0].message)

    def test_10_override_prop_companion_and_annotated_prop_caught(self):
        v1 = self.scan(
            "OverrideProp.kt",
            """
            class Impl : Base {
                init { println(flow.value) }
                override val flow = MutableStateFlow(0)
            }
            """,
        )
        self.assertEqual(len(v1), 1)
        v2 = self.scan(
            "CompanionInit.kt",
            """
            class Foo {
                companion object {
                    init { println(cache.size) }
                    private val cache = mutableMapOf<String, Int>()
                }
            }
            """,
        )
        self.assertEqual(len(v2), 1)
        v3 = self.scan(
            "AnnotatedProp.kt",
            """
            class Bar {
                init { println(items.size) }
                @Suppress("UNCHECKED_CAST", "DEPRECATION")
                private val items = mutableListOf<String>()
            }
            """,
        )
        self.assertEqual(len(v3), 1)

    def test_11_single_line_local_for_and_catch_shadowing_no_false_positive(self):
        v_ok = self.scan(
            "SingleLineLocals.kt",
            """
            class CleanSingleLine {
                init {
                    val state = 1; println(state)
                    for (item in listOf(1)) { println(item) }
                    for (elem in listOf(2)) println(elem)
                    try { f() } catch (err: Exception) { println(err) }
                }
                private val state = 0
                private val item = 0
                private val elem = 0
                private val err = 0
            }
            """,
        )
        self.assertEqual(v_ok, [])
        v_leak = self.scan(
            "PostForBug.kt",
            """
            class PostForLeak {
                init {
                    for (elem in listOf(1)) println(elem)
                    println(elem)
                }
                private val elem = 0
            }
            """,
        )
        self.assertEqual(len(v_leak), 1)
        self.assertIn("elem", v_leak[0].message)

    def test_12_init_multiline_named_args_and_lateinit_clean(self):
        v_ok = self.scan(
            "InitClean.kt",
            """
            class Clean {
                init {
                    val state = 42
                    println(state)
                    listOf(1).forEach { item -> println(item) }
                    helper(
                        state = 1,
                        item = 2,
                    )
                    val ref = Other::item
                    lateVal = "ready"
                    println(lateVal)
                }
                private val state = MutableStateFlow(0)
                private val item = "member"
                private lateinit var lateVal: String
            }
            """,
        )
        self.assertEqual(v_ok, [])

    def test_13_init_template_lateinit_read_and_quad_quote_caught(self):
        v_tmpl = self.scan(
            "InitTemplate.kt",
            """
            class TemplateBug {
                init { Log.d("T", "val=${state.value}") }
                private val state = MutableStateFlow(0)
            }
            """,
        )
        self.assertEqual(len(v_tmpl), 1)
        v_late = self.scan(
            "LateRead.kt",
            """
            class LateBug {
                init { println(lateVal.length) }
                private lateinit var lateVal: String
            }
            """,
        )
        self.assertEqual(len(v_late), 1)
        quad_src = 'class Quad {\n    val s = """hello "world""""\n    init { println(later) }\n    val later = 1\n}\n'
        self.assertEqual(len(self.scan("QuadQuote.kt", quad_src)), 1)

    def test_14_bare_handler_qualified_and_decl_exclusion(self):
        v_bad = self.scan(
            "BadHandler.java",
            """
            class Foo {
                Object a = new android.os.Handler();
                Object b = new Handler();
            }
            """,
        )
        self.assertEqual(len(v_bad), 2)
        self.assertTrue(all(x.rule == "BARE_HANDLER_NO_LOOPER" for x in v_bad))

        v_ok = self.scan(
            "GoodHandler.kt",
            """
            class Handler()
            fun Handler() {}
            val h1 = Handler(Looper.getMainLooper())
            val h2 = android.os.Handler(Looper.getMainLooper())
            val h3 = Handler() // boot-safety-ok: main thread only
            """,
        )
        self.assertEqual(v_ok, [])

    def test_15_cli_missing_path_and_bad_repo_return_2(self):
        r1 = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), str(self.td / "does_not_exist.kt")],
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(r1.returncode, 2)
        self.assertIn("does not exist", r1.stderr)

        r2 = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), "--repo", str(self.td), "--base", "HEAD~1"],
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(r2.returncode, 2)
        self.assertIn("git file discovery failed", r2.stderr)

    def test_16_settings_missing_for_user_in_systemui_and_services(self):
        v_sysui = self.scan(
            "packages/SystemUI/src/com/android/systemui/qs/BadSettings.kt",
            """
            package com.android.systemui.qs
            import android.provider.Settings
            fun readBad(cr: ContentResolver) {
                Settings.System.getInt(cr, "foo", 0)
                Settings.Secure.putString(cr, "bar", "baz")
                android.provider.Settings.System.getFloat(cr, "scale", 1f)
            }
            """,
        )
        self.assertEqual(len(v_sysui), 3)
        self.assertTrue(all(x.rule == "SETTINGS_MISSING_FOR_USER" for x in v_sysui))

        v_svc = self.scan(
            "services/core/java/com/android/server/wm/BadSvc.java",
            """
            package com.android.server.wm;
            import android.provider.Settings;
            class BadSvc {
                void f(ContentResolver cr) {
                    Settings.Secure.getLong(cr, "k", 0L);
                    Settings.System.putInt(cr, "k", 1);
                }
            }
            """,
        )
        self.assertEqual(len(v_svc), 2)
        self.assertTrue(all(x.rule == "SETTINGS_MISSING_FOR_USER" for x in v_svc))

        # Clean SystemUI/services code (ForUser, getUriFor, Settings.Global, waiver, comments)
        v_clean = self.scan(
            "packages/SystemUI/src/com/android/systemui/qs/GoodSettings.kt",
            """
            package com.android.systemui.qs
            import android.provider.Settings
            fun readGood(cr: ContentResolver) {
                Settings.System.getIntForUser(cr, "foo", 0, UserHandle.USER_CURRENT)
                Settings.Secure.putStringForUser(cr, "bar", "baz", UserHandle.USER_CURRENT)
                Settings.System.getUriFor("foo")
                Settings.Secure.getUriFor("bar")
                Settings.Global.getInt(cr, Settings.Global.AIRPLANE_MODE_ON, 0)
                Settings.Global.putInt(cr, Settings.Global.AIRPLANE_MODE_ON, 1)
                Settings.Global.getString(cr, Settings.Global.DEVICE_NAME)
                // Settings.System.getInt(cr, "commented", 0)
                Settings.System.getInt(cr, "waived", 0) // boot-safety-ok: user 0 intentional
            }
            """,
        )
        self.assertEqual(v_clean, [])

        # Regular app (outside SystemUI/services) must NOT be flagged
        v_app = self.scan(
            "packages/apps/Evolver/src/org/expressiveos/settings/Foo.kt",
            """
            package org.expressiveos.settings
            fun readInApp(cr: ContentResolver) {
                Settings.System.getInt(cr, "foo", 0)
                Settings.Secure.putString(cr, "bar", "baz")
            }
            """,
        )
        self.assertEqual(v_app, [])

    def test_17_register_receiver_missing_export_flag(self):
        v_bad_kt = self.scan(
            "BadReceiver.kt",
            """
            fun bind(ctx: Context, r: BroadcastReceiver) {
                ctx.registerReceiver(r, IntentFilter("com.example.A"))
                registerReceiver(
                    r,
                    IntentFilter("com.example.B"),
                )
            }
            """,
        )
        self.assertEqual(len(v_bad_kt), 2)
        self.assertTrue(all(x.rule == "REGISTER_RECEIVER_MISSING_EXPORT_FLAG" for x in v_bad_kt))

        v_bad_java = self.scan(
            "BadReceiver.java",
            """
            class Foo {
                Intent bind(Context ctx, BroadcastReceiver r, boolean flag) {
                    return flag ? ctx.registerReceiver(r, new IntentFilter("A")) : null;
                }
            }
            """,
        )
        self.assertEqual(len(v_bad_java), 1)
        self.assertEqual(v_bad_java[0].rule, "REGISTER_RECEIVER_MISSING_EXPORT_FLAG")

        v_clean = self.scan(
            "GoodReceiver.kt",
            """
            open class Base : ContextWrapper(null) {
                override fun registerReceiver(receiver: BroadcastReceiver?, filter: IntentFilter?): Intent? {
                    return null
                }
            }
            fun bindGood(
                ctx: Context,
                r: BroadcastReceiver,
                broadcastDispatcher: BroadcastDispatcher,
                localBroadcastManager: LocalBroadcastManager,
            ) {
                ctx.registerReceiver(r, IntentFilter("A"), Context.RECEIVER_NOT_EXPORTED)
                ctx.registerReceiver(
                    r,
                    IntentFilter("B"),
                    Context.RECEIVER_EXPORTED,
                )
                ctx.registerReceiver(r, IntentFilter("C"), "perm", handler, Context.RECEIVER_NOT_EXPORTED)
                // Sticky broadcast read with null receiver is exempt on Android 14+
                val sticky = ctx.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
                // Non-Context 2-arg helpers must not false-positive
                broadcastDispatcher.registerReceiver(r, IntentFilter("D"))
                localBroadcastManager.registerReceiver(r, IntentFilter("E"))
                LocalBroadcastManager.getInstance(ctx).registerReceiver(r, IntentFilter("F"))
                // Waiver
                ctx.registerReceiver(r, IntentFilter("G")) // boot-safety-ok: system broadcast only
            }
            """,
        )
        self.assertEqual(v_clean, [])


if __name__ == "__main__":
    unittest.main()
