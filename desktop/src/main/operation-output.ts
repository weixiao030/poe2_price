import type { Poe1PriceNotice, Poe2PriceNotice, TabletLayerStatus } from '../shared/operation-outcome'

// Collect the short, final result separately from the truncated display log.
export class OperationOutput {
  poe1PriceNotice?: Poe1PriceNotice
  poe2PriceNotice?: Poe2PriceNotice
  tabletAffixes?: TabletLayerStatus
  wholeTablets?: TabletLayerStatus
  languageMode?: 'localization'
  private pending = ''

  write(chunk: string) {
    const lines = (this.pending + chunk).split('\n')
    this.pending = lines.pop()!.slice(-512)
    for (const line of lines) this.parse(line)
  }

  end() {
    this.parse(this.pending)
    this.pending = ''
  }

  private parse(line: string) {
    const poe1 = /^__POE1_PRICES__(uniques-unavailable|partial|cached)\r?$/.exec(line)
    if (poe1) this.poe1PriceNotice = poe1[1] as Poe1PriceNotice
    const poe2 = /^__POE2_PRICES__(core|cached|runtime-failed)\r?$/.exec(line)
    if (poe2) this.poe2PriceNotice = poe2[1] as Poe2PriceNotice
    const match = /^__POE_TABLET_LAYER__(applied|unavailable|unknown|disabled)\r?$/.exec(line)
    if (match) this.tabletAffixes = match[1] as TabletLayerStatus
    const whole = /^__POE_WHOLE_TABLETS__(applied|unavailable|unknown|disabled)\r?$/.exec(line)
    if (whole) this.wholeTablets = whole[1] as TabletLayerStatus
    if (/^__POE_LANGUAGE_MODE__localization\r?$/.test(line)) this.languageMode = 'localization'
  }
}
