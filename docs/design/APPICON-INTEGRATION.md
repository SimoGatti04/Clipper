# AppIcon — integrazione Clip Stack

**Stato:** **R09-B/R09-C COMPLETE nella candidate privata**. La grafica A «Clip Stack» è approvata dal proprietario ai sensi di ADR-0003, il master e la provenienza sono verificati, il catalogo Xcode è integrato e la licenza MIT è applicata al master SVG e al raster PNG. La build non firmata da un export dei soli file staged è PASS. Nessun commit, remote o pubblicazione è stato eseguito.

## Grafica approvata

Il riferimento visivo è `concept-a-clip-stack.png`: sfondo blu, tre schede sovrapposte (blu scuro, turchese e bianca), play blu centrale e due tratti inferiori azzurri. La composizione non è stata ridisegnata.

## Sorgente e provenance

I file pubblicabili sono:

- `apps/ios/AppIconSource/ClipStack.svg` — master vettoriale originale, SHA-256 `f3baee70bc5fe665320c2b87dd9cf2ca340bf28a0ab733c32013457fb41b78a2`;
- `apps/ios/ClipperApp/Assets.xcassets/AppIcon.appiconset/ClipStack-1024.png` — raster 1024×1024, sRGB, senza canale alpha, SHA-256 `cf37b59c85aa44c390781cb43827e707b8865dc23c3583d42ffe471c83529352`;
- `apps/ios/AppIconSource/PROVENANCE.md` — nota pubblicabile, senza percorsi privati o metadati personali.

La provenienza dichiara che geometrie, gradiente e palette sono stati composti ex novo per Clipper, senza screenshot, loghi, personaggi, PNG AppIcon preesistenti o altre immagini di terzi. **Licenza:** MIT secondo la `LICENSE` di root, `Copyright (c) 2026 Simone Gatti`; la licenza si applica al master SVG e al raster PNG originali, non ai 46 PNG legacy.

Il raster è stato generato dal master con `rsvg-convert` 2.63.3. Il file prodotto è **pixel-identical** al riferimento approvato a 1024×1024 e alla relativa anteprima 60×60 (`AE = 0`).

## Catalogo Xcode

Il target corrente è iOS/iPadOS (`SDKROOT = iphoneos`, `TARGETED_DEVICE_FAMILY = 1,2`) e non contiene target watchOS o macOS. Il catalogo è stato semplificato a un unico slot universale iOS:

```json
{
  "images": [
    {
      "filename": "ClipStack-1024.png",
      "idiom": "universal",
      "platform": "ios",
      "size": "1024x1024"
    }
  ],
  "info": { "author": "xcode", "version": 1 }
}
```

I 46 PNG legacy restano nella working tree originale, ma sono ignorati e non entrano nell'index. La regola `.gitignore` mantiene l'esclusione e allowlista soltanto `ClipStack-1024.png`.

## Nome visualizzato

`apps/ios/ClipperApp/Info.plist` contiene:

```xml
<key>CFBundleDisplayName</key>
<string>Clip Stack</string>
```

Il bundle compilato riporta `CFBundleDisplayName = Clip Stack`, mentre `CFBundleName` resta `ClipperApp`, il bundle identifier resta `org.example.ClipperApp` e il progetto/repository tecnico resta `Clipper`. Non sono stati rinominati target, package Python, Keychain service, cache namespace o identificatori persistenti.

## Verifica clean-room

Da un export composto esclusivamente dai file staged:

- 69 file, un solo PNG, nessun PNG legacy;
- `actool` **PASS**, exit 0, con `Assets.car`, `AppIcon60x60@2x.png`, `AppIcon76x76@2x~ipad.png` e `CFBundleIcons`/`CFBundleIconName` nel partial plist;
- `xcodebuild build-for-testing` non firmata **PASS** fuori sandbox, exit 0;
- bundle risultante con `Assets.car`, icone compilate e `CFBundleDisplayName = Clip Stack`;
- il primo tentativo in sandbox può fallire per i servizi macro SwiftUI/CoreSimulator, non per asset o codice; il rilancio fuori sandbox è PASS;
- `xcodebuild test` **PASS** su iPhone 18 Pro: 4 test ID, 7 esecuzioni, 0 failure, 0 skipped. I test SwiftUI/UI sono ancora in larga parte placeholder e non sostituiscono una QA funzionale completa.

## Legacy e gate residui

I 46 PNG originali non vengono cancellati dalla fonte storica e non vengono pubblicati né coperti dalla MIT. La build pubblica non dipende più da file ignorati. La licenza è finalizzata; il gate release resta subordinato a identità Git, repository target, autorizzazioni al commit/history scan/push e QA release indipendente.
