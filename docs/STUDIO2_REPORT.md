# Studio 2 — strategie a bassa frequenza per capitali piccoli (8/12/2026)

Protocollo registrato **prima** dei test: [RESEARCH_PLAN.md §8](RESEARCH_PLAN.md) (commit `1dc3483`).
Riproduzione: `python -m atlas.research.study2 --budget 300` (dati in `research/data/`).

> Tutti i risultati sono **backtest su dati storici reali Kraken**, non operazioni effettive. Risultati
> passati non garantiscono risultati futuri.

## Condizioni del test

- **Commissioni** Kraken Pro livello 1: taker 0,80% (ordini a mercato), maker 0,40% (ordini limite del grid);
  slippage 0,05% e metà spread 0,05% sugli ordini a mercato. Ordine minimo: max(0,00005 BTC × prezzo, 5 €).
- **Budget** 300 € per periodo (verificato anche con 100 €).
- **Dati**: candele giornaliere ufficiali Kraken 19/12/2024 → 07/12/2026 (719 giorni, nessun buco) per
  DCA, DCA potenziato, grid e strategie su 1d; candele orarie 31/10/2025 → 08/12/2026 per 4h e per il
  controllo del grid.
- **Mercato nel periodo**: BTC da ~94.000 € (dicembre 2024) a un massimo di ~101.000 € (ottobre 2025),
  poi crollo fino a ~43.600 € (dicembre 2026), con un rimbalzo a ~75.000 € in mezzo. Ci sono rialzo,
  ribasso e fasi laterali, ma **il periodo è nel complesso fortemente ribassista**: è un test severo.
- **In-sample** 19/12/2024 → 23/02/2026 (parametri scelti solo qui); **out-of-sample** 23/02/2026 →
  07/12/2026 (mai usato per scegliere nulla).

## Risultati (budget 300 €)

### Accumulo su BTC (candele giornaliere)

| Strategia | Rendimento netto IS | Rendimento netto **OOS** | Costi OOS | Max drawdown OOS | Ordini OOS | Win rate OOS |
|---|---|---|---|---|---|---|
| Buy & hold BTC | −41,46% | **−24,40%** | 2,70 € (0,9%) | 48,12% | 1 | — |
| DCA semplice (ogni lunedì) | −34,72% | **−29,28%** | 2,70 € (0,9%) | 45,73% | 42 | 2,4%¹ |
| DCA potenziato (media 100 gg, soglia 20%, ×3)² | −34,72% | **−29,85%** | 2,70 € (0,9%) | 47,78% | 38 | 0,0%¹ |
| Grid BTC (passo 3%, 10 livelli, ricentra)³ | −2,59% | **−18,48%** | 14,09 € (4,7%) | 31,91% | 116 | 100%⁴ |

¹ Per il DCA: quota di acquisti in guadagno alla fine del periodo.
² Scelto in-sample tra 12 configurazioni. La configurazione "migliore" in-sample non si è mai attivata
(identica al DCA semplice): comprare di più nei cali, in un mercato che continuava a scendere, peggiorava i risultati.
³ Scelto in-sample tra 12 configurazioni. Costi in-sample: 32,79 € (10,9% del budget).
⁴ Tutti i cicli compra-vendi del grid sono in utile per costruzione; la perdita viene dalle monete comprate
nei cali e mai rivendute.

**Controllo del grid sui dati orari** (31/10/2025 → 08/12/2026, stessa configurazione): −37,4% con
l'ipotesi prudente, −37,6% con quella standard (l'ipotesi sull'ordine dei prezzi pesa poco), costi 6,6%
del budget, drawdown 46%. Nello stesso periodo BTC ha perso il 54%.

### Strategie a segnali con limite di ingressi al mese

| Versione | Dati | Scelta in-sample (tra 10) | Rendimento IS | Rendimento **OOS** | Costi OOS | Max DD OOS | Trade OOS | Win rate OOS | B&H BTC OOS | DCA OOS |
|---|---|---|---|---|---|---|---|---|---|---|
| 1d (conferma 1d) | 2 anni (operativi dal 17/07/2025) | volatility_squeeze, max 2/mese | +0,47% (1 trade) | **+0,30%** | 1,44 € (0,5%) | 1,49% | 2 | 100% | −35,18% | −29,25% |
| 4h (conferma 1d) | 13 mesi (operativi dal 05/06/2026) | trend_following, max 2/mese | +0,28% (1 trade) | **−1,00%** | 1,14 € | 1,00% | 1 | 0% | −41,75% | −32,00% |

Le altre strategie in-sample, su 1d: trend_pullback −1,55%/−2,45%, breakout −2,40%/−2,94%,
trend_following e mean_reversion 0 operazioni. Su 4h: trend_pullback −2,14%/−2,89%, breakout −0,80%.

### Con budget 100 €
Risultati percentuali quasi identici. Differenza importante: il **DCA con 100 €** fa solo 20 acquisti,
perché il minimo di 5 € esaurisce il budget dopo 20 settimane. Il grid con 10 livelli resta sopra i minimi
(10 € per ordine).

## Verifica dei criteri registrati

| Strategia | OOS ≥ DCA e ≥ B&H | DD OOS ≤ B&H | Costi ≤ 3% | IS ≥ DCA | ≥ 2 anni di dati | **Esito** |
|---|---|---|---|---|---|---|
| DCA semplice (vs B&H) | ✗ (−29,3% < −24,4%) | ✓ | ✓ | — | ✓ | ❌ non batte il B&H fuori campione |
| DCA potenziato | ✗ | ✓ | ✓ | = | ✓ | ❌ |
| Grid BTC | ✓ | ✓ | ✗ (4,7%) | ✓ | ✓ | ❌ costi troppo alti |
| Segnali 1d (volatility_squeeze, max 2/mese) | ✓ | ✓ | ✓ | ✓ (+0,47% vs DCA −13,56%) | ✓ | ⚠️ supera formalmente, **risultato non significativo** |
| Segnali 4h | ✗ (criterio 5) | ✓ | ✓ | ✓ | ✗ (13 mesi) | ❌ |

**Perché il caso 1d non è considerato validato.** In 16 mesi ha fatto 3 operazioni in tutto e ha avuto
una posizione aperta solo il 3% del tempo in-sample e il 9% fuori campione (con una piccola parte del
capitale, per via del rischio dell'1% per operazione): "batte" il mercato soprattutto perché il mercato è
crollato mentre lui era quasi sempre in liquidità. Con 3 operazioni non si può distinguere un vantaggio dal caso. Il piano registrato
non prevedeva un numero minimo di operazioni: è una lacuna, che dichiaro qui invece di correggerla a
posteriori. Restano però in vigore i criteri generali di promozione di ATLAS
(`atlas/strategy/validation.py`: almeno 30 operazioni fuori campione, più evidenza di paper trading),
che questa versione non soddisfa.

## Conclusione

- **Nessuna strategia attiva ha dimostrato di guadagnare** al netto dei costi in questi 2 anni.
- Il **grid** è stato quello che ha perso meno tra le strategie investite (−18,5% contro −24,4% del B&H
  fuori campione), ma con costi oltre la soglia e perdite comunque pesanti: in un ribasso accumula
  monete che scendono.
- Il **DCA semplice** ha costi bassissimi (0,9%), ma fuori campione ha perso più del buy & hold: non
  riduce il rischio di mercato, lo distribuisce nel tempo. Ha senso solo come scelta di risparmio di
  lungo periodo di chi accetta di vedere il capitale scendere anche del 45–50%, non come strategia
  di trading.
- Le **strategie a segnali su 1d/4h** con limite mensile costano poco e perdono poco, ma solo perché
  operano pochissimo: non c'è evidenza di un vantaggio.

**Raccomandazione onesta:** nessuna strategia è da attivare con denaro, né oggi né sulla base di questi
dati. Con 100–300 € l'unica conclusione supportata è che, in un mercato come quello del 2026, **non
operare ha battuto tutte le alternative**. ATLAS resta in paper trading con i portafogli ombra, per
raccogliere evidenza dal vivo.

**Integrazione nel bot:** nessuna nuova strategia integrata, perché nessuna ha superato la validazione in
modo significativo. Il limite di ingressi al mese è disponibile solo nel backtest (`max_entries_per_month`).
