---
trigger: glob
globs: "**/*.kt, **/*.java"
description: Enforces ExpressiveOS Kotlin/Compose/SystemUI boot-safety invariants and Virtual A/B bootloop forensics before ROM compilation or flashing.
---

# Android / Kotlin / Compose Boot-Safety & Virtual A/B Rules
- **Kotlin `init {}` order:** Declare all member `val`/`var` properties with backing fields (including `override val`/`var` and `companion object` properties) **above** any `init {}` block (`@Application applicationScope` uses `Dispatchers.Main.immediate`, executing synchronously inside `<init>`).
- **Off-main Dagger & Looper safety:** Never inject main-thread UI/Handler singletons eagerly into `SystemUIBg` `LifecycleListener`s or background `CoreStartable`s — wrap UI dependencies in `dagger.Lazy<T>` and never call bare `Handler()`, `new Handler()`, or `android.os.Handler()` without an explicit `Looper`.
- **Compose `SubcomposeLayout` under `IntrinsicSize` ban:** Never place `BoxWithConstraints`, `Lazy*`, `*TabRow`, `HorizontalPager`, `VerticalPager`, or `SubcomposeLayout` inside the content subtree of a composable using `IntrinsicSize.Min` or `IntrinsicSize.Max`.
- **Inherited code security audit:** On any inherited Evolution X / Axion / RisingOS code, audit exported components, binder caller UID/permission checks, package-name trust without UID+system checks, and world-readable settings.
- **Mandatory static gate:** Before building/flashing, run:
  `perl -e 'alarm 30; exec @ARGV' -- python3 -B .agents/skills/expressive-os-platform-audit/scripts/check-boot-safety.py --repo <repo> --base <base-ref>`
- **Virtual A/B bootloop forensics:** Never treat missing `/data` logs as pre-`post-fs-data` death (F2FS `checkpoint=disable` rolls back `/data` atomically on boot failure). Check `/metadata/bootstat/persist.sys.boot.reason`, `/sys/fs/pstore/console-ramoops-0`, and `/metadata/ota/` first. Never reflash on an unverified hypothesis; request explicit approval for one capped `/metadata/boot_debug/` logcat capture gated on the failing slot suffix.
