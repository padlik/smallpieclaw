## proposal Round 1

### 🟡 Addressed
- Carry snapshot stability, selection invariants, the exact manual command, empty-cache failure, and age/cooldown rules into the technical note and delta.

### 🔴 Outstanding
None; proposal frozen.

## design Round 1

PASS. Carry exact argument, configured-provider age, and navigation boundaries into the delta. Previous uses the boundaries of the same stable snapshot; it never subtracts a fixed page size.

### 🔴 Outstanding
None; design frozen.

## specs Round 1

### 🟡 Addressed
- Requested explicit ADR-0052 coverage for existing public metadata refresh.

### 🔴 Outstanding
- Qualify automatic refresh by cooldown eligibility to remove contradictory scenarios.

## specs Round 2

### 🔴 Fixed
- Automatic-refresh eligibility and cooldown no longer conflict.

### 🟡 Addressed
- Manifest records ADR-0052 and existing metadata refresh behavior.

### 🔴 Outstanding
- Restore universal wording on page ranges, navigation side effects, and opaque selection callbacks.

## specs Round 3

### 🔴 Fixed
- Universal scenarios cover every nonempty page, every selection callback, and both navigation directions.

### 🔴 Outstanding
None; specs frozen.

## tasks Round 1

PASS. Optional verification refinements: assert the navigation payload byte limit directly, and exercise old navigation and Select tokens across a refresh that leaves no candidates.

### 🔴 Outstanding
None; tasks frozen.
