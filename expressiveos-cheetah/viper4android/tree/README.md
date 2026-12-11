# vendor/extra/viper4android (ExpressiveOS: cheetah, husky and the Pixel 11s)

Staged by `expressiveos-cheetah/viper4android/apply-v4a.sh` from the ExpressiveOS repo; don't edit
it here, the next run puts the kit's copy back. Only the ExpressiveOS tree has it.

## What ships

| Installed as | From | Licence |
|---|---|---|
| `/system_ext/priv-app/ViPER4Android/ViPER4Android.apk` | ViPER4Android 2.1.2, the unmodified release APK (`com.llsl.viper4android`, signed by upstream) | GPL-3.0 (`LICENSE.app`) |
| `/system_ext/etc/permissions/privapp-permissions-com.llsl.viper4android.xml` | ExpressiveOS: grants `MODIFY_AUDIO_ROUTING` only | |
| `/system_ext/etc/sysconfig/hiddenapi-com.llsl.viper4android.xml` | ExpressiveOS: no hidden-API restrictions for the app | |
| `/vendor/lib64/soundfx/libv4a_re.so` (cheetah) | `common/files/libv4a_re_arm64-v8a.so` from the non-AIDL ViPERFX_RE v2.1.2 module zip, unmodified and unstripped | zip `LICENSE` GPL-2.0 (`LICENSE.driver`); the DSP inside is ViPERDSP, All Rights Reserved, personal and non-commercial use only (`NOTICE.viperdsp`); PFFFT/FFTPACK (`NOTICE.pffft`) |
| `/vendor/lib64/soundfx/libv4a_aidl.so` (husky) | `common/files/libv4a_aidl_arm64-v8a.so` from the AIDL ViPERFX_RE v2.1.2 module zip, unmodified and unstripped | the zip has no `LICENSE`; ViPERDSP (`NOTICE.viperdsp`); PFFFT/FFTPACK (`NOTICE.pffft`) |
| `/vendor/etc/audio_effects_config.xml` (husky) | `common/audio_effects_config.xml` from the same AIDL zip, unmodified | as above |
| `/product/vendor_overlay/0/lib64/soundfx/libv4a_aidl.so` and `/product/vendor_overlay/0/etc/audio_effects_config.xml` (the Pixel 11s) | The same two AIDL files (`Android.mk`), laid over `/vendor/lib64/soundfx` and `/vendor/etc` at boot by `/product/etc/init/init.viper4android.rc` | as above |

On cheetah, Evolution X's libeffects loads `/vendor/lib64/soundfx/libv4a_re.so` by itself, so
`audio_effects.xml` stays stock. On husky, Google's audio HAL loads the libraries that
`/vendor/etc/audio_effects_config.xml` names; husky's vendor has none of its own, so the AIDL zip's
config is it. On kodiak, whose vendor is Google's read-only image, the same two files sit in
`/product/vendor_overlay/0`, and `init.viper4android.rc` lays them over the two vendor folders at
boot (read-only overlayfs, with an off switch: `persist.eos.v4a.off`). `viper4android.te`,
`file_contexts`, `service_contexts` and `property_contexts` here are kodiak's product policy for it.

## Sources

- App: https://github.com/likelikeslike/ViPER4Android, tag `2.1.2`
  (`99dcea9bb001e9b756659bce1702be92e1234e4a`). Release asset
  https://github.com/likelikeslike/ViPER4Android/releases/download/2.1.2/ViPER4Android-2.1.2.apk,
  sha256 `e53c3b9d6594e74961e66997a1b8b54736dfc0748f283a2ad47a384e8d3d9bae`.
- Driver: https://github.com/likelikeslike/ViPERFX_RE, tag `v2.1.2`
  (`997a6e97e65543965fac4c90a91f4ad11bda7ed1`), with its ViPERDSP submodule
  https://github.com/likelikeslike/ViPERDSP at `f515736383586c6cc62990a517b8d1b809b92d03`. Release
  asset https://github.com/likelikeslike/ViPERFX_RE/releases/download/v2.1.2/ViPER4Android-RE-v2.1.2.zip,
  sha256 `16155702c772c4ba68b2dd0bd8c0b3cc5c0d2811b8e9bf4fca99ebd1343342f3`; the library's sha256 is
  `ad0c7978e9076f9f4b2f4a4869e2e9144d56a02b89f013f0885deb7be452177b`.
- AIDL driver: the same release, asset
  https://github.com/likelikeslike/ViPERFX_RE/releases/download/v2.1.2/ViPER4Android-RE-AIDL-v2.1.2.zip,
  sha256 `2f3393663894b58b8f9e6d8895922eb9c2607745541588546ce0354317020a35`; the library's sha256 is
  `c0cf4393852a5b88e8a808fafb8b501a86fda5005843db31d60792e96c57fa08`. ViPERFX_RE publishes no source
  for the AIDL driver itself (its DSP is the ViPERDSP above).
- ExpressiveOS hosts the exact sources it has (the app, ViPERFX_RE and ViPERDSP) next to each release.

`NOTICE.viperdsp` is ViPERDSP's `README.md` lines 5-10 and `NOTICE.pffft` is the licence comment at
the top of ViPERDSP's `viper/utils/pffft.c` (lines 1-53), both verbatim.

## Credits

- ViPER4Android app: likelikeslike.
- ViPER4Android RE driver (ViPERFX_RE, authors as its module.prop lists them): pittvandewitt,
  MrWhite214, Zackptg5, Martmists, Iscle and llsl.
- Original ViPER4Android and its DSP: Zhuhang and ViPER520.
- PFFFT: Julien Pommier; FFTPACK: Paul Swarztrauber (NCAR).
