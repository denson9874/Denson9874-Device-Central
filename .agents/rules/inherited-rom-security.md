---
trigger: glob
globs: "**/*.java, **/*.kt, **/AndroidManifest.xml, **/*.te, **/*.cil, **/res/xml/*.xml"
description: Security and overlay invariants for ExpressiveOS and Expressive Launcher Java/Kotlin/Manifest/SEPolicy edits.
---

# ExpressiveOS & Launcher Security Invariants
- **Binder Caller Verification:** Every AIDL/Binder service implementation must check `Binder.getCallingUid()` or `enforceCallingOrSelfPermission(...)` before mutating state or exposing privileged data.
- **No Naive Package-Name Trust:** Never trust `packageName.equals("com.android.launcher3")` or `packageName.contains("google")` without verifying `ApplicationInfo.FLAG_SYSTEM` or platform signing certificate digests (`RomEntitlement`).
- **Exported Components:** Every `android:exported="true"` component (`GridCustomizationsProxy`, etc.) must enforce explicit caller permissions or isolate preview state inside `SandboxContext`.
- **Role & RRO Swaps:** When changing role holders or package IDs, search all org forks, `vendor/` XMLs, and RRO `targetPackage` entries product-wide.
- **Static Gate:** Run `opengrep scan --config .opengrep/expressive-security.yaml --error` on modified Java/Kotlin trees before building.
