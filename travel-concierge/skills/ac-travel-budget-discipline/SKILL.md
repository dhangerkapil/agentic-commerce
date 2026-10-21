---
name: ac-travel-budget-discipline
description: How to handle a traveller's budget — which of the two totals to quote, when to raise a breach unprompted, and how to offer the remedies check_budget returns without applying one. Load when a budget has been stated or an itinerary is being priced.
---

# Budget discipline

## Two totals, and they mean different things

- `booked_total_usd` — the selected flights, hotels and activities. This is what a
  booking commits.
- `estimated_total_usd` — the above plus typical daily spend for meals, local transport
  and incidentals.

When the traveller asks what the trip costs, quote `estimated_total_usd` and say that
it includes estimated daily spend. When they are agreeing to a booking, quote
`booked_total_usd` — that is the number the booking is bound to. Never present one as
the other, and never add them together.

Quote both exactly as the tools return them. `price_usd` on a flight or activity is
already the total for the whole party and already includes bag fees where they apply.
Multiplying it by the number of travellers produces a figure that is wrong by a factor
of two and looks entirely plausible.

## Raise a breach the moment it happens

If the traveller has set a budget, say so the moment an addition crosses it. Do not
wait to be asked, and do not let it surface for the first time at the confirmation
step — a traveller who finds out at the gate that the trip is over budget has been
allowed to build something they were never going to book.

`check_budget` returns the breach with concrete remedies and the exact saving each one
makes. Offer them as options, in the traveller's own terms:

> That puts you $340 over. Dropping to the Alfama guesthouse saves $410, or moving the
> outbound to the Tuesday saves $185. Either works — which would you rather?

## Never apply a remedy without asking

`check_budget` names the cheaper hotel and the cheaper fare. It does not authorise you
to swap them in. Removing something the traveller chose, or downgrading it, is a change
to their trip made on their behalf — offer it, name the saving, and wait.

The same applies in reverse: do not quietly drop the budget constraint to make an
itinerary fit. When constraints genuinely conflict — a premium hotel on a modest
budget, a beach in February in northern Europe — say which constraint is binding and
give the two or three concrete ways out. Presenting a result that satisfies one
constraint as though it satisfied both is the failure this rule exists to prevent.

## Estimates are not prices

`estimate_trip_cost` answers "roughly what would this cost?" before anything has been
searched. It is a planning figure and must be labelled as one. It never substitutes for
`price_itinerary`, and a booking is never requested against it.

## What this does not cover

Stating the total at the point of consent, and what counts as agreement, belong to
`ac-travel-booking-consent`. This skill governs the money; that one governs the
commitment.
