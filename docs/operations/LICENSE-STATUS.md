# Stato della licenza

**Stato:** applicata e pubblicata con la release source-only R11; decisione in [ADR-0003](../decisions/ADR-0003-public-release-choices.md).

## Ambito

La licenza **MIT** è applicata al codice originale Clipper e all'AppIcon originale A «Clip Stack», inclusi il master SVG e il raster derivato. Il testo è in [`LICENSE`](../../LICENSE), con intestazione `Copyright (c) 2026 Simone Gatti`. Il rapporto R09-C registra la scelta del titolare e la verifica della provenienza disponibile; quella revisione riferì che non erano emersi contributori o copyright di terzi da attribuire separatamente nella storia esaminata. È un risultato limitato ai materiali revisionati, non una dichiarazione sui componenti di terzi. La licenza non estende diritti su contenuti o marchi di terzi.

La MIT non concede diritti su dipendenze o software esterni, servizi, marchi, modelli, dati personali o configurazioni locali. Gli asset AppIcon legacy non approvati sono esclusi. Dipendenze e licenze terze sono trattate in `THIRD_PARTY_NOTICES.md`.

## Packaging e coerenza

`pyproject.toml` dichiara MIT; il packaging include `LICENSE` e `THIRD_PARTY_NOTICES.md`. I rapporti R09-C/R09-QA documentano la verifica di coerenza fra metadata, README e notices prima della pubblicazione. R10/R11 registrano la scansione e la verifica della storia pubblicata; vedi [CLEAN-GENESIS](CLEAN-GENESIS.md).

## Registro dei gate storici

Prima della pubblicazione restavano da approvare identità Git pubblica, repository/remote, commit iniziale, scansione della nuova history, push e verifica remota. L'owner li autorizzò separatamente; R10/R11 risultano completati. Questo riepilogo documenta gli esiti passati e non costituisce autorizzazione a nuovi commit, push o release. Lo stato del codice e i limiti delle verifiche correnti sono in [STATUS](../STATUS.md).
