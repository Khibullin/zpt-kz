# Editable repricer proposals

The last two columns form the group “Предложение репрайсера −3%”; the header
uses the actual saved discount. “Новая цена” contains an editable proposal and
existing file-selection checkbox; “Изменение” shows its delta in KZT and percent
against our price in the current monitoring. Monitoring candidates now show a
calculation without creating an approved competitor quote.

“Сохранить предложения” records batch-bound audit entries. It changes no
catalogue, ACTIVE, listing, inventory or Kaspi price. Edits survive refresh and
percentage recalculation; clearing an override returns to the computed price.
Export still requires existing approval, source fingerprint and price validation.
A changed draft must be saved before download; the signed plan rejects concurrent
monitoring or edits. Existing unchecked rows stay unchecked after panel refresh.

The owner's exception 8126100U851025 always keeps our price and has no export
selection. It remains excluded after a new monitoring or ACTIVE import.

Checks cover readonly draft persistence, delta calculation, invalid and stale
input, unconfirmed observations, floor enforcement, selected XLSX cells and the
article exception. The client test verifies immediate change calculation.

## Explicit selection replaces manager confirmation

The owner now chooses prices using unchecked-by-default checkboxes. Download uses
exactly those displayed proposals, without requiring a decision in Details.
The server validates SKU uniqueness, quantity, positive price, reduction, known
floor, source fingerprint and freshness for automatically calculated proposals.
A missing cost/MIN does not block the owner's established cost-independent flow.
No approval is invented or written. 8126100U851025 remains unselectable and its
original ACTIVE price remains unchanged in the generated workbook.
