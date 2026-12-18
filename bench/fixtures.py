"""Generates the synthetic project "Lagerwerk" that the benchmark tasks run on.

Everything is invented and derived from a fixed seed: a C# part with several large files, a Python
package, an application log and a script that prints a long build output. No network access, no
files from anywhere else. A second part (data files, a Unity-style scene, a git history) comes from
`fixtures_extra.py`; the project is written as a git repository. The facts that `tasks.toml` relies on (method names, line numbers, times
in the log) come from `--facts`; `tasks.toml` pins the hash of the project it was written for.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import random
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fixtures_extra    # noqa: E402

USAGE = """Usage:
  python bench/fixtures.py <target folder>   generate the project (folder must be empty or missing)
  python bench/fixtures.py --facts           print the facts tasks.toml relies on
  python bench/fixtures.py --hash            print only the hash of the project"""

SEED = 20261209
PROJECT_NAME = "lagerwerk"


# --------------------------------------------------------------------------------------------
# C#: filler methods
# --------------------------------------------------------------------------------------------

_CS_TEMPLATES = [
    '''        /// <summary>@Doc@</summary>
        @acc@ decimal @Name@(string @p@Key, int divisor)
        {
            if (string.IsNullOrEmpty(@p@Key))
            {
                throw new ArgumentException("@p@Key must not be empty", nameof(@p@Key));
            }
            decimal total = 0m;
            foreach (var entry in _totals)
            {
                if (entry.Key.StartsWith(@p@Key, StringComparison.Ordinal))
                {
                    total += entry.Value * @k1@m;
                }
            }
            if (total > @k2@m)
            {
                _journal.Add("@Name@: capped " + @p@Key);
                total = @k2@m;
            }
            _audit.Record("@evt@", @p@Key, total.ToString(CultureInfo.InvariantCulture));
            return Math.Round(total / Math.Max(1, divisor), 2);
        }
''',
    '''        /// <summary>@Doc@</summary>
        @acc@ bool @Name@(string @p@Key, int amount)
        {
            int current;
            if (!_counters.TryGetValue(@p@Key, out current))
            {
                current = 0;
            }
            current += amount;
            _counters[@p@Key] = current;
            if (current < @n1@)
            {
                return false;
            }
            if (current % @n2@ == 0)
            {
                _journal.Add("@Name@: threshold reached for " + @p@Key + " at " + current);
                _audit.Record("@evt@", @p@Key, current.ToString(CultureInfo.InvariantCulture));
            }
            return true;
        }
''',
    '''        /// <summary>@Doc@</summary>
        @acc@ List<string> @Name@(string prefix, int limit)
        {
            var result = new List<string>();
            for (int i = _journal.Count - 1; i >= 0 && result.Count < limit; i--)
            {
                string line = _journal[i];
                if (line.Length > @n1@)
                {
                    line = line.Substring(0, @n1@);
                }
                if (prefix == null || line.StartsWith(prefix, StringComparison.OrdinalIgnoreCase))
                {
                    result.Add(line);
                }
            }
            result.Reverse();
            return result;
        }
''',
    '''        /// <summary>@Doc@</summary>
        @acc@ string @Name@(IEnumerable<string> @p@Keys)
        {
            var sb = new StringBuilder();
            int n = 0;
            foreach (string key in @p@Keys)
            {
                decimal value;
                if (!_totals.TryGetValue(key, out value))
                {
                    continue;
                }
                if (n > 0)
                {
                    sb.Append("; ");
                }
                sb.Append(key).Append('=').Append(value.ToString("0.00", CultureInfo.InvariantCulture));
                n++;
                if (n >= @n1@)
                {
                    sb.Append("; ...");
                    break;
                }
            }
            return n == 0 ? "@empty@" : sb.ToString();
        }
''',
    '''        /// <summary>@Doc@</summary>
        @acc@ decimal @Name@(decimal value, string mode)
        {
            switch (mode)
            {
                case "strict":
                    value = Math.Min(value, @k1@m);
                    break;
                case "lenient":
                    value = Math.Min(value, @k2@m);
                    break;
                case "off":
                    return value;
                default:
                    throw new ArgumentOutOfRangeException(nameof(mode), mode, "unknown mode");
            }
            if (value < 0m)
            {
                _journal.Add("@Name@: negative value clamped");
                value = 0m;
            }
            return Math.Round(value, @n3@);
        }
''',
    '''        /// <summary>@Doc@</summary>
        @acc@ bool @Name@(string @p@Key, out decimal share)
        {
            share = 0m;
            decimal part;
            if (!_totals.TryGetValue(@p@Key, out part))
            {
                return false;
            }
            decimal sum = 0m;
            foreach (decimal v in _totals.Values)
            {
                sum += Math.Abs(v);
            }
            if (sum == 0m)
            {
                return false;
            }
            share = Math.Round(part / sum * @n2@m, 4);
            _counters["@evt@"] = (_counters.ContainsKey("@evt@") ? _counters["@evt@"] : 0) + 1;
            return share >= @k3@m;
        }
''',
]

_CS_DOCS = [
    "Aggregates the @noun@ figures for one @p@ and writes an audit entry.",
    "Maintenance helper for @noun@; called from the nightly job.",
    "Returns the @noun@ view used by the back-office screens.",
    "Internal bookkeeping for @noun@. Kept for the legacy importer.",
    "Checks the @noun@ limits of a single @p@.",
    "Computes the @noun@ ratio; see the operations handbook, chapter @n1@.",
]

_SHARED_FIELDS = '''        private readonly Dictionary<string, decimal> _totals = new Dictionary<string, decimal>();
        private readonly Dictionary<string, int> _counters = new Dictionary<string, int>();
        private readonly List<string> _journal = new List<string>();
'''


def _split_camel(name: str) -> str:
    return re.sub(r"(?<!^)([A-Z])", r" \1", name).lower()


def _cs_filler(rng: random.Random, cls: str, name: str, access: str, param: str) -> str:
    tpl = rng.choice(_CS_TEMPLATES)
    noun = _split_camel(name)
    values = {
        "Name": name,
        "acc": access,
        "p": param,
        "evt": cls.lower() + "." + noun.replace(" ", "-"),
        "k1": "%d.%02d" % (rng.randint(0, 3), rng.randint(5, 95)),
        "k2": "%d.0" % (rng.randint(2, 90) * 50),
        "k3": "0.%02d" % rng.randint(5, 60),
        "n1": str(rng.choice([8, 12, 16, 24, 40, 64, 80, 120])),
        "n2": str(rng.choice([5, 10, 25, 50, 100])),
        "n3": str(rng.choice([2, 3, 4])),
        "empty": "(no %s)" % noun,
        "noun": noun,
    }
    values["Doc"] = rng.choice(_CS_DOCS)
    text = tpl
    for _ in range(2):                      # the doc line contains placeholders itself
        for key, value in values.items():
            text = text.replace("@%s@" % key, value)
    return text


def _cs_class(rng: random.Random, *, cls: str, summary: str, head: str, core: list[str], verbs: list[str],
              nouns: list[str], param: str, target_chars: int, public_share: float,
              forced_private: list[str] = ()) -> str:
    """One large class: the hand-written core methods, spread between generated ones."""
    usings = "using System;\nusing System.Collections.Generic;\nusing System.Globalization;\nusing System.Text;\n\n"
    names = [v + n for v in verbs for n in nouns]
    rng.shuffle(names)
    names = list(forced_private) + [n for n in names if n not in forced_private]
    fillers: list[str] = []
    size = len(usings) + len(head) + sum(len(c) + 1 for c in core) + 200
    i = 0
    while size < target_chars and i < len(names):
        if i < len(forced_private):
            access = "private"
        else:
            roll = rng.random()
            access = "public" if roll < public_share else ("internal" if roll < public_share + 0.2 else "private")
        fillers.append(_cs_filler(rng, cls, names[i], access, param))
        size += len(fillers[-1]) + 1
        i += 1
    # core methods at evenly spaced positions, never first
    members: list[str] = list(fillers)
    step = max(1, len(members) // (len(core) + 1))
    for k, method in enumerate(core):
        members.insert(min(len(members), (k + 1) * step + k), method)
    body = "\n".join(members)
    return (f"{usings}namespace Lagerwerk\n{{\n    /// <summary>{summary}</summary>\n    public sealed class {cls}\n    {{\n"
            f"{head}\n{body}    }}\n}}\n")


# --------------------------------------------------------------------------------------------
# C#: hand-written parts
# --------------------------------------------------------------------------------------------

MODELS_CS = '''using System;
using System.Collections.Generic;

namespace Lagerwerk
{
    public enum OrderStatus
    {
        New,
        Accepted,
        Backordered,
        Shipped,
        Cancelled
    }

    public sealed class OrderLine
    {
        public string Sku { get; set; }
        public int Quantity { get; set; }
        public decimal UnitPrice { get; set; }
        public decimal WeightKg { get; set; }
    }

    public sealed class Order
    {
        public string Id { get; set; }
        public string CustomerId { get; set; }
        public List<OrderLine> Lines { get; } = new List<OrderLine>();
        public OrderStatus Status { get; set; }
        public DateTime CreatedAt { get; set; }
        public int RetryCount { get; set; }

        public decimal TotalWeightKg()
        {
            decimal sum = 0m;
            foreach (OrderLine line in Lines)
            {
                sum += line.WeightKg * line.Quantity;
            }
            return sum;
        }
    }

    public sealed class Reservation
    {
        public string Id { get; set; }
        public string OrderId { get; set; }
        public string Sku { get; set; }
        public int Quantity { get; set; }
        public DateTime ExpiresAt { get; set; }
        public bool Committed { get; set; }
    }

    public sealed class ReservationResult
    {
        public bool Success { get; set; }
        public string MissingSku { get; set; }
        public List<string> ReservationIds { get; } = new List<string>();
    }

    public sealed class Quote
    {
        public string OrderId { get; set; }
        public decimal Net { get; set; }
        public decimal Discount { get; set; }
        public List<string> AppliedRules { get; } = new List<string>();
    }

    public sealed class Parcel
    {
        public int Number { get; set; }
        public decimal WeightKg { get; set; }
        public List<string> BinCodes { get; } = new List<string>();
    }

    public sealed class ShipmentPlan
    {
        public string OrderId { get; set; }
        public string Carrier { get; set; }
        public List<Parcel> Parcels { get; } = new List<Parcel>();
    }
}
'''

IPRICERULE_CS = '''using System;

namespace Lagerwerk
{
    /// <summary>A step in the price calculation of one order line.</summary>
    public interface IPriceRule
    {
        string Name { get; }

        /// <summary>Position in the rule chain, see PricingEngine.</summary>
        int Priority { get; }

        decimal Apply(OrderLine line, decimal price, DateTime today);
    }
}
'''

VOLUME_RULE_CS = '''using System;
using System.Collections.Generic;

namespace Lagerwerk
{
    /// <summary>Tiered discount by ordered quantity.</summary>
    public sealed class VolumeDiscountRule : IPriceRule
    {
        private readonly SortedDictionary<int, decimal> _tiers = new SortedDictionary<int, decimal>();

        public VolumeDiscountRule()
        {
            _tiers[10] = 0.02m;
            _tiers[50] = 0.05m;
            _tiers[200] = 0.08m;
            _tiers[1000] = 0.12m;
        }

        public string Name
        {
            get { return "volume"; }
        }

        public int Priority
        {
            get { return 10; }
        }

        public decimal Apply(OrderLine line, decimal price, DateTime today)
        {
            if (line == null)
            {
                throw new ArgumentNullException(nameof(line));
            }
            decimal rate = RateFor(line.Quantity);
            if (rate == 0m)
            {
                return price;
            }
            return Math.Round(price * (1m - rate), 4);
        }

        public decimal RateFor(int quantity)
        {
            decimal rate = 0m;
            foreach (KeyValuePair<int, decimal> tier in _tiers)
            {
                if (quantity >= tier.Key)
                {
                    rate = tier.Value;
                }
            }
            return rate;
        }

        public void SetTier(int fromQuantity, decimal rate)
        {
            if (rate < 0m || rate >= 1m)
            {
                throw new ArgumentOutOfRangeException(nameof(rate));
            }
            _tiers[fromQuantity] = rate;
        }

        // Old flat discount from before the tier table. No caller left.
        private decimal LegacyFlatDiscount(decimal price, int quantity)
        {
            if (quantity > 100)
            {
                return price * 0.95m;
            }
            return price;
        }
    }
}
'''

SEASONAL_RULE_CS = '''using System;
using System.Collections.Generic;

namespace Lagerwerk
{
    /// <summary>Surcharge or markdown depending on the month and the product family.</summary>
    public sealed class SeasonalPriceRule : IPriceRule
    {
        private readonly Dictionary<int, decimal> _factorByMonth = new Dictionary<int, decimal>();
        private readonly HashSet<string> _exemptFamilies = new HashSet<string>(StringComparer.OrdinalIgnoreCase);

        public SeasonalPriceRule(IDictionary<int, decimal> calendar)
        {
            for (int month = 1; month <= 12; month++)
            {
                _factorByMonth[month] = 1.00m;
            }
            _factorByMonth[11] = 1.04m;
            _factorByMonth[12] = 1.06m;
            _factorByMonth[1] = 0.97m;
            if (calendar != null)
            {
                foreach (KeyValuePair<int, decimal> entry in calendar)
                {
                    _factorByMonth[entry.Key] = entry.Value;
                }
            }
            _exemptFamilies.Add("SPARE");
            _exemptFamilies.Add("SVC");
        }

        public string Name
        {
            get { return "seasonal"; }
        }

        public int Priority
        {
            get { return 20; }
        }

        public decimal Apply(OrderLine line, decimal price, DateTime today)
        {
            if (line == null)
            {
                throw new ArgumentNullException(nameof(line));
            }
            if (IsExempt(line.Sku))
            {
                return price;
            }
            return Math.Round(price * _factorByMonth[today.Month], 4);
        }

        public bool IsExempt(string sku)
        {
            if (string.IsNullOrEmpty(sku))
            {
                return true;
            }
            int dash = sku.IndexOf('-');
            string family = dash > 0 ? sku.Substring(0, dash) : sku;
            return _exemptFamilies.Contains(family);
        }

        public void Exempt(string family)
        {
            _exemptFamilies.Add(family);
        }
    }
}
'''

AUDIT_HEAD = '''        private readonly List<string> _entries = new List<string>();
        private readonly Dictionary<string, int> _byEvent = new Dictionary<string, int>();
        private readonly Dictionary<string, decimal> _totals = new Dictionary<string, decimal>();
        private readonly Dictionary<string, int> _counters = new Dictionary<string, int>();
        private readonly List<string> _journal = new List<string>();
        private readonly AuditTrail _audit;
        private readonly Func<DateTime> _clock;

        public AuditTrail(Func<DateTime> clock)
        {
            _clock = clock ?? (() => DateTime.UtcNow);
            _audit = this;
        }

        public int Count
        {
            get { return _entries.Count; }
        }
'''

AUDIT_CORE = [
    '''        /// <summary>Appends one entry. Every other class reports through this method.</summary>
        public void Record(string evt, string subject, string detail)
        {
            if (string.IsNullOrEmpty(evt))
            {
                throw new ArgumentException("evt must not be empty", nameof(evt));
            }
            string stamp = _clock().ToString("yyyy-MM-ddTHH:mm:ss", CultureInfo.InvariantCulture);
            _entries.Add(stamp + " " + evt + " " + (subject ?? "-") + " " + (detail ?? ""));
            _byEvent[evt] = (_byEvent.ContainsKey(evt) ? _byEvent[evt] : 0) + 1;
            if (_entries.Count > 50000)
            {
                _entries.RemoveRange(0, 10000);
            }
        }
''',
    '''        public int CountByEvent(string evt)
        {
            int n;
            return _byEvent.TryGetValue(evt, out n) ? n : 0;
        }
''',
    '''        public List<string> Recent(int max)
        {
            int start = Math.Max(0, _entries.Count - max);
            return _entries.GetRange(start, _entries.Count - start);
        }
''',
]

LEDGER_HEAD = _SHARED_FIELDS + '''        private readonly Dictionary<string, int> _onHand = new Dictionary<string, int>(StringComparer.Ordinal);
        private readonly Dictionary<string, Reservation> _reservations = new Dictionary<string, Reservation>();
        private readonly Dictionary<string, List<string>> _binsBySku = new Dictionary<string, List<string>>();
        private readonly AuditTrail _audit;
        private readonly TimeSpan _reservationLifetime = TimeSpan.FromMinutes(45);
        private int _nextReservation = 1;

        public InventoryLedger(AuditTrail audit)
        {
            _audit = audit ?? throw new ArgumentNullException(nameof(audit));
        }

        public int OpenReservationCount
        {
            get { return _reservations.Count; }
        }
'''

LEDGER_CORE = [
    '''        /// <summary>Books received goods onto a bin.</summary>
        public void ReceiveGoods(string sku, int quantity, string binCode)
        {
            if (quantity <= 0)
            {
                throw new ArgumentOutOfRangeException(nameof(quantity));
            }
            _onHand[sku] = GetOnHand(sku) + quantity;
            List<string> bins;
            if (!_binsBySku.TryGetValue(sku, out bins))
            {
                bins = new List<string>();
                _binsBySku[sku] = bins;
            }
            if (!bins.Contains(binCode))
            {
                bins.Add(binCode);
            }
            _audit.Record("inventory.receive", sku, quantity + "@" + binCode);
        }
''',
    '''        /// <summary>Quantity that can still be promised: on hand minus open reservations.</summary>
        public int GetAvailable(string sku)
        {
            int reserved = 0;
            foreach (Reservation reservation in _reservations.Values)
            {
                if (reservation.Sku == sku && !reservation.Committed)
                {
                    reserved += reservation.Quantity;
                }
            }
            return GetOnHand(sku) - reserved;
        }
''',
    '''        /// <summary>Reserves every line of the order or nothing at all.</summary>
        public ReservationResult ReserveStock(Order order, DateTime now)
        {
            var result = new ReservationResult();
            foreach (OrderLine line in order.Lines)
            {
                if (GetAvailable(line.Sku) < line.Quantity)
                {
                    result.Success = false;
                    result.MissingSku = line.Sku;
                    foreach (string id in result.ReservationIds)
                    {
                        _reservations.Remove(id);
                    }
                    result.ReservationIds.Clear();
                    _audit.Record("inventory.reserve-failed", order.Id, line.Sku);
                    return result;
                }
                var reservation = new Reservation
                {
                    Id = "R" + (_nextReservation++).ToString("D6", CultureInfo.InvariantCulture),
                    OrderId = order.Id,
                    Sku = line.Sku,
                    Quantity = line.Quantity,
                    ExpiresAt = now + _reservationLifetime
                };
                _reservations[reservation.Id] = reservation;
                result.ReservationIds.Add(reservation.Id);
            }
            result.Success = true;
            _audit.Record("inventory.reserve", order.Id, result.ReservationIds.Count.ToString(CultureInfo.InvariantCulture));
            return result;
        }
''',
    '''        /// <summary>Turns a reservation into a booking: the goods leave the stock.</summary>
        public void CommitReservation(string reservationId)
        {
            Reservation reservation;
            if (!_reservations.TryGetValue(reservationId, out reservation))
            {
                throw new KeyNotFoundException("unknown reservation " + reservationId);
            }
            reservation.Committed = true;
            _onHand[reservation.Sku] = GetOnHand(reservation.Sku) - reservation.Quantity;
            _reservations.Remove(reservationId);
            _audit.Record("inventory.commit", reservation.OrderId, reservationId);
        }
''',
    '''        public bool CancelReservation(string reservationId)
        {
            if (!_reservations.Remove(reservationId))
            {
                return false;
            }
            _audit.Record("inventory.cancel", reservationId, "");
            return true;
        }
''',
    '''        /// <summary>Number of open reservations that run out within the given span.</summary>
        public int CountExpiringSoon(DateTime now, TimeSpan within)
        {
            int n = 0;
            foreach (Reservation reservation in _reservations.Values)
            {
                if (!reservation.Committed && reservation.ExpiresAt > now && reservation.ExpiresAt <= now + within)
                {
                    n++;
                }
            }
            return n;
        }
''',
    '''        /// <summary>Drops reservations whose lifetime is over, so the stock can be promised again.</summary>
        public int ReleaseExpiredReservations(DateTime now)
        {
            int released = 0;
            foreach (Reservation reservation in new List<Reservation>(_reservations.Values))
            {
                if (reservation.Committed)
                {
                    continue;
                }
                if (reservation.ExpiresAt > now)
                {
                    _reservations.Remove(reservation.Id);
                    _journal.Add("released " + reservation.Id + " of order " + reservation.OrderId);
                    released++;
                }
            }
            if (released > 0)
            {
                _audit.Record("inventory.release-expired", "-", released.ToString(CultureInfo.InvariantCulture));
            }
            return released;
        }
''',
    '''        /// <summary>Bins that hold the article, fullest first is not guaranteed.</summary>
        public List<string> LocateBins(string sku)
        {
            List<string> bins;
            if (!_binsBySku.TryGetValue(sku, out bins))
            {
                return new List<string>();
            }
            return new List<string>(bins);
        }
''',
    '''        private int GetOnHand(string sku)
        {
            int quantity;
            return _onHand.TryGetValue(sku, out quantity) ? quantity : 0;
        }
''',
]

PRICING_HEAD = _SHARED_FIELDS + '''        private readonly List<IPriceRule> _rules = new List<IPriceRule>();
        private readonly AuditTrail _audit;
        private readonly Func<DateTime> _clock;

        public PricingEngine(AuditTrail audit, Func<DateTime> clock, IDictionary<int, decimal> calendar)
        {
            _audit = audit ?? throw new ArgumentNullException(nameof(audit));
            _clock = clock ?? (() => DateTime.UtcNow);
            _rules.Add(new SeasonalPriceRule(calendar));
            _rules.Add(new VolumeDiscountRule());
            _rules.Sort((a, b) => a.Priority.CompareTo(b.Priority));
        }
'''

PRICING_CORE = [
    '''        /// <summary>Prices every line of the order by running it through the rule chain.</summary>
        public Quote QuoteOrder(Order order)
        {
            var quote = new Quote { OrderId = order.Id };
            DateTime today = _clock();
            decimal list = 0m;
            decimal net = 0m;
            foreach (OrderLine line in order.Lines)
            {
                decimal price = line.UnitPrice;
                foreach (IPriceRule rule in _rules)
                {
                    decimal before = price;
                    price = rule.Apply(line, price, today);
                    if (price != before && !quote.AppliedRules.Contains(rule.Name))
                    {
                        quote.AppliedRules.Add(rule.Name);
                    }
                }
                list += line.UnitPrice * line.Quantity;
                net += price * line.Quantity;
            }
            quote.Net = Math.Round(net, 2);
            quote.Discount = Math.Round(list - net, 2);
            _totals[order.CustomerId] = (_totals.ContainsKey(order.CustomerId) ? _totals[order.CustomerId] : 0m) + quote.Net;
            _audit.Record("pricing.quote", order.Id, quote.Net.ToString(CultureInfo.InvariantCulture));
            return quote;
        }
''',
    '''        public void AddRule(IPriceRule rule)
        {
            if (rule == null)
            {
                throw new ArgumentNullException(nameof(rule));
            }
            _rules.Add(rule);
            _rules.Sort((a, b) => a.Priority.CompareTo(b.Priority));
        }
''',
]

PLANNER_HEAD = _SHARED_FIELDS + '''        /// <summary>Heaviest parcel the carriers accept.</summary>
        public const decimal MaxParcelWeightKg = 31.5m;

        private readonly InventoryLedger _ledger;
        private readonly AuditTrail _audit;
        private string _defaultCarrier = "NORDPAK";

        public ShipmentPlanner(InventoryLedger ledger, AuditTrail audit)
        {
            _ledger = ledger ?? throw new ArgumentNullException(nameof(ledger));
            _audit = audit ?? throw new ArgumentNullException(nameof(audit));
        }
'''

PLANNER_CORE = [
    '''        /// <summary>Builds the parcels of an order and names the bins to pick from.</summary>
        public ShipmentPlan PlanShipment(Order order, Quote quote)
        {
            var plan = new ShipmentPlan { OrderId = order.Id, Carrier = ChooseCarrier(order, quote) };
            decimal weight = order.TotalWeightKg();
            if (weight > MaxParcelWeightKg)
            {
                SplitIntoParcels(order, plan);
            }
            else
            {
                var parcel = new Parcel { Number = 1, WeightKg = weight };
                foreach (OrderLine line in order.Lines)
                {
                    AddBins(parcel, line.Sku);
                }
                plan.Parcels.Add(parcel);
            }
            _audit.Record("shipping.plan", order.Id, plan.Parcels.Count + " parcel(s) via " + plan.Carrier);
            return plan;
        }
''',
    '''        private void SplitIntoParcels(Order order, ShipmentPlan plan)
        {
            var current = new Parcel { Number = 1 };
            foreach (OrderLine line in order.Lines)
            {
                for (int unit = 0; unit < line.Quantity; unit++)
                {
                    if (current.WeightKg + line.WeightKg > MaxParcelWeightKg && current.WeightKg > 0m)
                    {
                        plan.Parcels.Add(current);
                        current = new Parcel { Number = plan.Parcels.Count + 1 };
                    }
                    current.WeightKg += line.WeightKg;
                }
                AddBins(current, line.Sku);
            }
            plan.Parcels.Add(current);
        }
''',
    '''        private void AddBins(Parcel parcel, string sku)
        {
            foreach (string bin in _ledger.LocateBins(sku))
            {
                if (IsWellFormedBinCode(bin) && !parcel.BinCodes.Contains(bin))
                {
                    parcel.BinCodes.Add(bin);
                }
            }
        }
''',
    '''        private string ChooseCarrier(Order order, Quote quote)
        {
            if (quote != null && quote.Net >= 2500m)
            {
                return "KURIER-EXPRESS";
            }
            return order.TotalWeightKg() > 4 * MaxParcelWeightKg ? "SPEDITION-HAAS" : _defaultCarrier;
        }
''',
    '''        /// <summary>Format only: aisle letter, three digits, dash, two digits, dash, level digit.</summary>
        internal static bool IsWellFormedBinCode(string code)
        {
            if (code == null || code.Length != 9)
            {
                return false;
            }
            return char.IsLetter(code[0]) && code[4] == '-' && code[7] == '-' && char.IsDigit(code[8]);
        }
''',
]

PROCESSOR_HEAD = _SHARED_FIELDS + '''        public const int MaxRetryAttempts = 3;

        private readonly InventoryLedger _ledger;
        private readonly PricingEngine _pricing;
        private readonly ShipmentPlanner _planner;
        private readonly AuditTrail _audit;
        private readonly Func<DateTime> _clock;
        private readonly Queue<Order> _retryQueue = new Queue<Order>();
        private readonly Dictionary<string, ShipmentPlan> _plans = new Dictionary<string, ShipmentPlan>();

        public OrderProcessor(InventoryLedger ledger, PricingEngine pricing, ShipmentPlanner planner, AuditTrail audit, Func<DateTime> clock)
        {
            _ledger = ledger ?? throw new ArgumentNullException(nameof(ledger));
            _pricing = pricing ?? throw new ArgumentNullException(nameof(pricing));
            _planner = planner ?? throw new ArgumentNullException(nameof(planner));
            _audit = audit ?? throw new ArgumentNullException(nameof(audit));
            _clock = clock ?? (() => DateTime.UtcNow);
        }
'''

PROCESSOR_CORE = [
    '''        /// <summary>Entry point for a new order.</summary>
        public OrderStatus Submit(Order order)
        {
            if (order == null)
            {
                throw new ArgumentNullException(nameof(order));
            }
            if (order.Lines.Count == 0)
            {
                order.Status = OrderStatus.Cancelled;
                _audit.Record("order.rejected", order.Id, "no lines");
                return order.Status;
            }
            ReservationResult reservation = _ledger.ReserveStock(order, _clock());
            if (!reservation.Success)
            {
                order.Status = OrderStatus.Backordered;
                ScheduleRetry(order);
                return order.Status;
            }
            Quote quote = _pricing.QuoteOrder(order);
            ShipmentPlan plan = _planner.PlanShipment(order, quote);
            foreach (string reservationId in reservation.ReservationIds)
            {
                _ledger.CommitReservation(reservationId);
            }
            _plans[order.Id] = plan;
            order.Status = OrderStatus.Accepted;
            _audit.Record("order.accepted", order.Id, quote.Net.ToString(CultureInfo.InvariantCulture));
            return order.Status;
        }
''',
    '''        private void ScheduleRetry(Order order)
        {
            if (order.RetryCount >= MaxRetryAttempts)
            {
                order.Status = OrderStatus.Cancelled;
                _audit.Record("order.cancelled", order.Id, "retries exhausted");
                return;
            }
            order.RetryCount++;
            _retryQueue.Enqueue(order);
            _audit.Record("order.backordered", order.Id, "attempt " + order.RetryCount);
        }
''',
    '''        /// <summary>Called by the scheduler: frees stale reservations, then tries the waiting orders again.</summary>
        public int ProcessRetries()
        {
            _ledger.ReleaseExpiredReservations(_clock());
            int accepted = 0;
            int pending = _retryQueue.Count;
            for (int i = 0; i < pending; i++)
            {
                Order order = _retryQueue.Dequeue();
                if (Submit(order) == OrderStatus.Accepted)
                {
                    accepted++;
                }
            }
            return accepted;
        }
''',
    '''        public ShipmentPlan GetPlan(string orderId)
        {
            ShipmentPlan plan;
            return _plans.TryGetValue(orderId, out plan) ? plan : null;
        }
''',
]


def _cs_files(rng: random.Random) -> dict[str, str]:
    files = {
        "src/Lagerwerk/Models.cs": MODELS_CS,
        "src/Lagerwerk/IPriceRule.cs": IPRICERULE_CS,
        "src/Lagerwerk/VolumeDiscountRule.cs": VOLUME_RULE_CS,
        "src/Lagerwerk/SeasonalPriceRule.cs": SEASONAL_RULE_CS,
    }
    files["src/Lagerwerk/AuditTrail.cs"] = _cs_class(
        rng, cls="AuditTrail", summary="In-memory audit log shared by all services.", head=AUDIT_HEAD, core=AUDIT_CORE,
        verbs=["Export", "Prune", "Digest", "Index"], nouns=["Entries", "EventStats", "SubjectHistory", "Retention"],
        param="subject", target_chars=11000, public_share=0.4)
    files["src/Lagerwerk/InventoryLedger.cs"] = _cs_class(
        rng, cls="InventoryLedger", summary="Stock on hand, bins and reservations.", head=LEDGER_HEAD, core=LEDGER_CORE,
        verbs=["Recount", "Reconcile", "Summarize", "Rebalance", "Estimate", "Snapshot", "Forecast", "Trim"],
        nouns=["BinLevels", "SafetyStock", "InboundPallets", "CycleCounts", "Shrinkage", "ReorderPoints", "LotAges", "AisleLoad"],
        param="sku", target_chars=42000, public_share=0.12,
        forced_private=["RecountShrinkage", "ForecastAisleLoad", "TrimLotAges"])
    files["src/Lagerwerk/PricingEngine.cs"] = _cs_class(
        rng, cls="PricingEngine", summary="Runs order lines through the price rules.", head=PRICING_HEAD, core=PRICING_CORE,
        verbs=["Derive", "Recalculate", "Review", "Publish", "Compare", "Freeze"],
        nouns=["CustomerTiers", "MarginBands", "PriceLists", "RebateAccruals", "CurrencyRounding", "PromoBudgets", "FloorPrices"],
        param="customer", target_chars=29000, public_share=0.3)
    files["src/Lagerwerk/ShipmentPlanner.cs"] = _cs_class(
        rng, cls="ShipmentPlanner", summary="Parcels, carriers and pick locations for accepted orders.", head=PLANNER_HEAD,
        core=PLANNER_CORE, verbs=["Assign", "Balance", "Measure", "Consolidate", "Reroute", "Rank"],
        nouns=["DockSlots", "CarrierQuotas", "PalletHeights", "RouteLegs", "PickWaves", "CutoffTimes", "ZoneLoads"],
        param="route", target_chars=33000, public_share=0.3)
    files["src/Lagerwerk/OrderProcessor.cs"] = _cs_class(
        rng, cls="OrderProcessor", summary="Takes orders in and drives them through stock, pricing and shipping.",
        head=PROCESSOR_HEAD, core=PROCESSOR_CORE, verbs=["Collect", "Escalate", "Reopen", "Archive", "Throttle", "Tally", "Flag"],
        nouns=["CustomerHolds", "FraudScores", "BackorderAges", "ChannelVolumes", "ReturnRequests", "CreditLimits", "SlaBreaches"],
        param="order", target_chars=38000, public_share=0.3)
    return files


# --------------------------------------------------------------------------------------------
# Python package
# --------------------------------------------------------------------------------------------

UNITS_PY = '''"""Weight conversion for the import and export jobs."""

_TO_KG = {
    "kg": 1.0,
    "g": 0.001,
    "lb": 0.45359237,
    "oz": 0.028349523125,
}


def to_kg(value: float, unit: str) -> float:
    """Convert a weight to kilograms. Unknown units raise ValueError."""
    try:
        factor = _TO_KG[unit.strip().lower()]
    except KeyError:
        raise ValueError(f"unknown unit: {unit!r}") from None
    return round(value * factor, 3)


def supported_units() -> list[str]:
    return sorted(_TO_KG)
'''

EXPORT_PY = '''"""Nightly export of shipped parcels to the carrier portal."""
from __future__ import annotations

import csv
import io
import logging

from .units import to_kg

log = logging.getLogger("lagerwerk.export")

MANIFEST_COLUMNS = ["parcel", "order", "warehouse", "weight_kg", "carrier"]


def build_manifest(rows: list[dict]) -> list[dict]:
    """One manifest line per parcel row of the shipping table."""
    manifest = []
    for row in rows:
        weight = to_kg(float(row["weight"]), row.get("unit", "kg"))
        manifest.append({
            "parcel": row["parcel_no"],
            "order": row["order_id"],
            "warehouse": row["warehouse_id"],
            "weight_kg": weight,
            "carrier": row.get("carrier", "NORDPAK"),
        })
    return manifest


def render_csv(manifest: list[dict]) -> str:
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=MANIFEST_COLUMNS, lineterminator="\\n")
    writer.writeheader()
    for line in manifest:
        writer.writerow(line)
    return out.getvalue()


def run_export(batch_id: str, rows: list[dict], upload) -> int:
    """Build and upload one batch. Returns the number of parcels."""
    try:
        manifest = build_manifest(rows)
    except Exception:
        log.exception("export job failed for batch %s", batch_id)
        raise
    upload(batch_id, render_csv(manifest))
    log.info("export batch %s uploaded, %d parcels", batch_id, len(manifest))
    return len(manifest)
'''

CARRIER_PY = '''"""Client for the carrier rate service."""
from __future__ import annotations

import logging
import time

log = logging.getLogger("lagerwerk.carrier")

RATE_TIMEOUT_SECONDS = 30


class CarrierClient:
    def __init__(self, transport, clock=time.monotonic):
        self._transport = transport
        self._clock = clock
        self._cache: dict[str, float] = {}

    def fetch_rates(self, carrier: str, zone: str) -> float:
        """Current rate per kilogram; falls back to nothing, the caller decides."""
        started = self._clock()
        reply = self._transport.request("GET", f"/rates/{carrier}/{zone}", timeout=RATE_TIMEOUT_SECONDS)
        if reply is None:
            waited = self._clock() - started
            raise TimeoutError(f"carrier API did not answer within {RATE_TIMEOUT_SECONDS}s (waited {waited:.0f}s)")
        rate = float(reply["rate"])
        self._cache[f"{carrier}/{zone}"] = rate
        return rate

    def cached_rate(self, carrier: str, zone: str) -> float | None:
        return self._cache.get(f"{carrier}/{zone}")
'''

SYNC_HEAD = '''"""Synchronises stock figures between the warehouse database and the shop."""
from __future__ import annotations

import logging
from collections import defaultdict

log = logging.getLogger("lagerwerk.sync")

_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"

'''

SYNC_CORE = [
    '''def _bin_check_digit(code: str) -> int:
    """Check digit of a bin code: weighted sum of its alphanumeric positions, modulo 97."""
    total = 0
    weight = 3
    for ch in code.upper():
        if ch == "-":
            continue
        total += _ALPHABET.index(ch) * weight
        weight = 7 if weight == 3 else 3
    return total % 97
''',
    '''def verify_bin_code(code: str, expected: int) -> bool:
    try:
        return _bin_check_digit(code) == expected
    except ValueError:
        log.warning("bin code %r contains characters outside the alphabet", code)
        return False
''',
    '''def _average_fill(levels: list[int], capacity: int) -> float:
    """Mean fill ratio of the bins of one aisle."""
    used = sum(levels)
    return used / (capacity * len(levels))
''',
    '''def aisle_report(aisles: dict[str, list[int]], capacity: int) -> dict[str, float]:
    report = {}
    for aisle, levels in sorted(aisles.items()):
        report[aisle] = round(_average_fill(levels, capacity), 3)
    return report
''',
]

_PY_TEMPLATES = [
    '''def @name@(records: list[dict], @p@: str, limit: int = @n1@) -> list[dict]:
    """@Doc@"""
    selected = []
    for record in records:
        if record.get("@field@") != @p@:
            continue
        if record.get("quantity", 0) < @n2@:
            log.debug("@name@: skipping %s, quantity below @n2@", record.get("sku"))
            continue
        selected.append(record)
        if len(selected) >= limit:
            break
    return selected
''',
    '''def @name@(records: list[dict], factor: float = @k1@) -> dict[str, float]:
    """@Doc@"""
    totals: dict[str, float] = defaultdict(float)
    for record in records:
        key = record.get("@field@") or "unknown"
        totals[key] += record.get("quantity", 0) * factor
    for key in list(totals):
        if totals[key] > @n3@:
            log.warning("@name@: %s exceeds @n3@", key)
            totals[key] = float(@n3@)
    return dict(totals)
''',
    '''def @name@(shop: dict[str, int], warehouse: dict[str, int], tolerance: int = @n2@) -> list[tuple[str, int, int]]:
    """@Doc@"""
    differences = []
    for sku in sorted(set(shop) | set(warehouse)):
        left = shop.get(sku, 0)
        right = warehouse.get(sku, 0)
        if abs(left - right) > tolerance:
            differences.append((sku, left, right))
    if len(differences) > @n1@:
        log.warning("@name@: %d differences, only the first @n1@ are reported", len(differences))
        differences = differences[:@n1@]
    return differences
''',
    '''def @name@(lines: list[str], prefix: str = "@prefix@") -> list[str]:
    """@Doc@"""
    cleaned = []
    seen = set()
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if not line.startswith(prefix):
            line = prefix + line
        if line in seen:
            continue
        seen.add(line)
        cleaned.append(line[:@n3@])
    return cleaned
''',
]

_PY_DOCS = [
    "Part of the hourly sync cycle; see docs of the shop connector.",
    "Helper for the reconciliation report.",
    "Used by the nightly full sync only.",
    "Kept for the old CSV importer, new code calls the batch variant.",
]


def _sync_py(rng: random.Random, target_chars: int) -> str:
    verbs = ["collect", "merge", "filter", "diff", "normalise", "rollup", "stage", "prune", "rank", "sample"]
    nouns = ["stock_levels", "shop_listings", "pending_moves", "bin_transfers", "price_updates", "returns", "inbound_notes", "cycle_counts"]
    names = [v + "_" + n for v in verbs for n in nouns]
    rng.shuffle(names)
    parts: list[str] = []
    size = len(SYNC_HEAD) + sum(len(c) + 2 for c in SYNC_CORE)
    i = 0
    while size < target_chars:
        tpl = rng.choice(_PY_TEMPLATES)
        values = {
            "name": ("_" if rng.random() < 0.35 else "") + names[i],
            "p": rng.choice(["warehouse", "zone", "channel", "supplier"]),
            "field": rng.choice(["warehouse", "zone", "channel", "supplier", "family"]),
            "n1": str(rng.choice([20, 50, 100, 250])),
            "n2": str(rng.choice([1, 2, 5, 10])),
            "n3": str(rng.choice([80, 120, 500, 2000, 10000])),
            "k1": "%.2f" % rng.uniform(0.5, 1.5),
            "prefix": rng.choice(["LW-", "SKU:", "WH/", "BIN "]),
            "Doc": rng.choice(_PY_DOCS),
        }
        text = tpl
        for key, value in values.items():
            text = text.replace("@%s@" % key, value)
        parts.append(text)
        size += len(text) + 2
        i += 1
    step = max(1, len(parts) // (len(SYNC_CORE) + 1))
    for k, func in enumerate(SYNC_CORE):
        parts.insert(min(len(parts), (k + 1) * step + k), func)
    return SYNC_HEAD + "\n\n".join(parts)


def _py_files(rng: random.Random) -> dict[str, str]:
    return {
        "lagerwerk_tools/__init__.py": '"""Jobs around the Lagerwerk warehouse service: sync, export, carrier rates."""\n',
        "lagerwerk_tools/units.py": UNITS_PY,
        "lagerwerk_tools/export.py": EXPORT_PY,
        "lagerwerk_tools/carrier.py": CARRIER_PY,
        "lagerwerk_tools/sync.py": _sync_py(rng, 30000),
    }


def _line_of(text: str, needle: str) -> int:
    for no, line in enumerate(text.split("\n"), 1):
        if needle in line:
            return no
    raise ValueError(needle)


# --------------------------------------------------------------------------------------------
# Log
# --------------------------------------------------------------------------------------------

_ROUTINE = [
    ("INFO", "lagerwerk.sync", "sync cycle {n} started for warehouse WH-{w:02d}"),
    ("INFO", "lagerwerk.sync", "sync cycle {n} finished: {a} listings updated, {b} unchanged in {ms} ms"),
    ("INFO", "lagerwerk.orders", "order SO-{o} accepted, {a} lines, net {eur}.{ct:02d} EUR"),
    ("INFO", "lagerwerk.orders", "order SO-{o} picked in zone Z{w} by station {b}"),
    ("INFO", "lagerwerk.shipping", "parcel {o}-{b} handed to NORDPAK, {a}.{ct:02d} kg"),
    ("INFO", "lagerwerk.export", "export batch B-{o} uploaded, {a} parcels"),
    ("INFO", "lagerwerk.http", 'GET /api/stock/LW-{o} 200 {ms} ms'),
    ("INFO", "lagerwerk.http", 'POST /api/orders 201 {ms} ms'),
    ("DEBUG", "lagerwerk.cache", "cache hit for price list PL-{w:02d} ({ms} entries)"),
    ("DEBUG", "lagerwerk.sync", "listing LW-{o} unchanged, skipping"),
    ("WARNING", "lagerwerk.db", "slow query ({ms}0 ms): SELECT sku, qty FROM stock WHERE warehouse = {w}"),
    ("WARNING", "lagerwerk.export", "export retry scheduled for batch B-{o} in {a} s"),
]
_ROUTINE_WEIGHTS = [10, 10, 14, 10, 9, 3, 16, 8, 7, 8, 3, 2]

# single-line errors without traceback: noise for anyone who only counts the word ERROR
_PLAIN_ERRORS = [
    ("lagerwerk.carrier", "rate lookup for zone {w} failed, using cached rates"),
    ("lagerwerk.http", "POST /api/orders 422 validation failed: field quantity"),
]


def _traceback(kind: str, lines_at: dict[str, int], batch: str) -> tuple[str, str, list[str]]:
    """(logger, message, traceback lines) for one of the three planted failures."""
    if kind == "export":
        return ("lagerwerk.export", f"export job failed for batch {batch}", [
            "Traceback (most recent call last):",
            f'  File "/srv/lagerwerk/lagerwerk_tools/export.py", line {lines_at["export_call"]}, in run_export',
            "    manifest = build_manifest(rows)",
            f'  File "/srv/lagerwerk/lagerwerk_tools/export.py", line {lines_at["export_raise"]}, in build_manifest',
            '    "warehouse": row["warehouse_id"],',
            "KeyError: 'warehouse_id'",
        ])
    if kind == "carrier":
        return ("lagerwerk.carrier", "rate refresh aborted", [
            "Traceback (most recent call last):",
            '  File "/srv/lagerwerk/jobs/rates.py", line 58, in refresh',
            "    rate = client.fetch_rates(carrier, zone)",
            f'  File "/srv/lagerwerk/lagerwerk_tools/carrier.py", line {lines_at["carrier_raise"]}, in fetch_rates',
            '    raise TimeoutError(f"carrier API did not answer within {RATE_TIMEOUT_SECONDS}s (waited {waited:.0f}s)")',
            "TimeoutError: carrier API did not answer within 30s (waited 30s)",
        ])
    return ("lagerwerk.sync", "aisle report failed", [
        "Traceback (most recent call last):",
        f'  File "/srv/lagerwerk/lagerwerk_tools/sync.py", line {lines_at["sync_call"]}, in aisle_report',
        "    report[aisle] = round(_average_fill(levels, capacity), 3)",
        f'  File "/srv/lagerwerk/lagerwerk_tools/sync.py", line {lines_at["sync_raise"]}, in _average_fill',
        "    return used / (capacity * len(levels))",
        "ZeroDivisionError: division by zero",
    ])


def _log(rng: random.Random, lines_at: dict[str, int]) -> tuple[str, dict]:
    entries = 3050
    # positions of the planted failures among the routine entries
    planted = {}
    for pos in [905, 1190, 1502, 1777, 2101, 2460, 2812]:
        planted[pos] = "export"
    for pos in [640, 1911, 2955]:
        planted[pos] = "carrier"
    planted[2333] = "sync"
    plain = set(rng.sample(range(100, entries - 100), 14)) - set(planted)

    now = dt.datetime(2026, 3, 14, 6, 0, 0)
    out: list[str] = []
    facts: dict = {"export_times": [], "carrier_times": [], "sync_times": [], "plain_errors": 0}
    cycle = 4100
    for i in range(entries):
        now += dt.timedelta(seconds=rng.randint(4, 21), milliseconds=rng.randint(0, 999))
        stamp = now.strftime("%Y-%m-%d %H:%M:%S") + ",%03d" % (now.microsecond // 1000)
        if i in planted:
            logger, message, trace = _traceback(planted[i], lines_at, "B-%d" % rng.randint(20000, 29999))
            out.append(f"{stamp} ERROR {logger}: {message}")
            out.extend(trace)
            facts[planted[i] + "_times"].append(now.strftime("%H:%M:%S"))
            continue
        if i in plain:
            logger, message = rng.choice(_PLAIN_ERRORS)
            out.append(f"{stamp} ERROR {logger}: " + message.format(w=rng.randint(1, 9)))
            facts["plain_errors"] += 1
            continue
        level, logger, message = rng.choices(_ROUTINE, weights=_ROUTINE_WEIGHTS)[0]
        if "sync cycle {n} started" in message:
            cycle += 1
        out.append(f"{stamp} {level} {logger}: " + message.format(
            n=cycle, w=rng.randint(1, 9), a=rng.randint(1, 60), b=rng.randint(1, 400), ms=rng.randint(3, 950),
            o=rng.randint(100000, 999999), eur=rng.randint(12, 4800), ct=rng.randint(0, 99)))
    return "\n".join(out) + "\n", facts


# --------------------------------------------------------------------------------------------
# Build script
# --------------------------------------------------------------------------------------------

BUILD_PY = r'''"""Stand-in for the project's build tool: prints what a release build prints.

    python tools/build.py           the core library only
    python tools/build.py --full    all modules including the generated ones
"""
import sys

PREFIX = ["Order", "Pallet", "Parcel", "Carrier", "Stock", "Bin", "Route", "Invoice", "Customer", "Tariff", "Dock", "Wave"]
SUFFIX = ["Dto", "Mapper", "Validator", "Repository", "Handler", "Query", "Serializer", "Policy", "Factory", "View"]
MODULES = ["Lagerwerk.Core", "Lagerwerk.Contracts", "Lagerwerk.Persistence", "Lagerwerk.Api", "Lagerwerk.Reports"]


def unit_name(i):
    return PREFIX[(i * 7) % len(PREFIX)] + SUFFIX[(i * 3 + i // 10) % len(SUFFIX)] + ("" if i < 120 else str(i // 120 + 1))


def main(full):
    units = 420 if full else 85
    error_at = 233 if full else 47
    warn_at = {23: "CS0168", 66: "CS0219", 151: "CS0168", 260: "CS0612", 318: "CS0219", 391: "CS0168"}
    out = []
    out.append("lwbuild 4.2.1  configuration=Release  target=%s" % ("all" if full else "core"))
    out.append("[restore] reading packages.lock.json")
    for k, pkg in enumerate(["Lagerwerk.Sdk 3.1.4", "Nordpak.Client 2.0.9", "CsvKit 5.2.0", "TinyJson 1.8.2", "Clockwork 0.9.7"]):
        out.append("[restore] %-22s up to date (%d ms)" % (pkg, 12 + k * 7))
    out.append("[analyzer] ruleset 'errorprone-default' loaded, 148 rules")
    errors = 0
    warnings = 0
    for i in range(1, units + 1):
        module = MODULES[(i * 5 // units) % len(MODULES)] if full else MODULES[0]
        name = unit_name(i)
        ms = (i * 37) % 90 + 12
        out.append("[%4d/%d] csc  src/%s/%s.cs -> obj/Release/%s/%s.obj  (%d ms)" % (i, units, module, name, module, name, ms))
        if i in warn_at:
            warnings += 1
            out.append("src/%s/%s.cs(%d,%d): warning %s: variable declared but never used [%s]"
                       % (module, name, 20 + i % 70, 9 + i % 20, warn_at[i], module))
        if i == error_at:
            errors += 1
            if full:
                out.append("src/Lagerwerk.Persistence/RouteLegStore.cs(412,27): error CS0103: "
                           "The name 'parcelWeigth' does not exist in the current context [Lagerwerk.Persistence]")
            else:
                out.append("src/Lagerwerk.Core/TariffTable.cs(288,19): error CS1061: "
                           "'TariffRow' does not contain a definition for 'ValidUntil' [Lagerwerk.Core]")
        if i % 50 == 0:
            out.append("[analyzer] %d units checked, 0 findings" % i)
    out.append("[link] skipped, compile step did not succeed")
    for k in range(1, 9):
        out.append("[cleanup] removing obj/Release/tmp%02d" % k)
    out.append("BUILD FAILED  (%d error, %d warnings)  see compiler output above" % (errors, warnings))
    sys.stdout.write("\n".join(out) + "\n")
    return 1


if __name__ == "__main__":
    sys.exit(main("--full" in sys.argv[1:]))
'''

README_MD = '''# Lagerwerk

Order handling for a small warehouse.

- `src/Lagerwerk/` C# service: orders, stock, pricing, shipping
- `lagerwerk_tools/` Python jobs: sync with the shop, export to the carrier, rates
- `logs/app.log` log of the Python jobs from the last working day
- `tools/build.py` release build (`python tools/build.py`, add `--full` for all modules)
'''


# --------------------------------------------------------------------------------------------
# Assembly
# --------------------------------------------------------------------------------------------

def _build_base() -> tuple[dict[str, str], dict]:
    """The files of the first part of the project (C#, Python, log, build script) and their facts."""
    rng = random.Random(SEED)
    files: dict[str, str] = {"README.md": README_MD}
    files.update(_cs_files(rng))
    py = _py_files(rng)
    files.update(py)
    lines_at = {
        "export_call": _line_of(py["lagerwerk_tools/export.py"], "manifest = build_manifest(rows)"),
        "export_raise": _line_of(py["lagerwerk_tools/export.py"], '"warehouse": row["warehouse_id"]'),
        "carrier_raise": _line_of(py["lagerwerk_tools/carrier.py"], "raise TimeoutError"),
        "sync_call": _line_of(py["lagerwerk_tools/sync.py"], "report[aisle] = round(_average_fill"),
        "sync_raise": _line_of(py["lagerwerk_tools/sync.py"], "return used / (capacity * len(levels))"),
    }
    log_text, log_facts = _log(rng, lines_at)
    files["logs/app.log"] = log_text
    files["tools/build.py"] = BUILD_PY

    ledger = files["src/Lagerwerk/InventoryLedger.cs"]
    planner = files["src/Lagerwerk/ShipmentPlanner.cs"]
    facts = {
        "sizes": {path: len(text) for path, text in sorted(files.items())},
        "ledger_public_methods": re.findall(r"^        public (?!InventoryLedger\b)[\w<>\[\]]+ (\w+)\(", ledger, re.M),
        "ledger_other_methods": re.findall(r"^        (?:private|internal)(?: static)? [\w<>\[\]]+ (\w+)\(", ledger, re.M),
        "ledger_lines": ledger.count("\n"),
        "ledger_bug_line": _line_of(ledger, "if (reservation.ExpiresAt > now)"),
        "max_parcel_weight_line": _line_of(planner, "public const decimal MaxParcelWeightKg"),
        "check_digit_line": _line_of(py["lagerwerk_tools/sync.py"], "def _bin_check_digit"),
        "log": log_facts,
        "log_lines": log_text.count("\n"),
    }
    return files, facts


def build_all() -> tuple[dict[str, str], dict, list[dict], dict[str, dict[str, str]]]:
    """Files of the last commit, facts, the commits of the history, and the expected files of the
    delta scenarios. The second part (data files, Unity scene, history) comes from fixtures_extra."""
    base, facts = _build_base()
    files, commits, extra_facts, expected = fixtures_extra.build(base)
    facts["sizes"] = {path: len(text) for path, text in sorted(files.items())}
    facts.update(extra_facts)
    return files, facts, commits, expected


def build() -> tuple[dict[str, str], dict]:
    """All files of the project (the state of the last commit) as {relative path: text}, plus the facts
    the tasks rely on."""
    files, facts, _, _ = build_all()
    return files, facts


def expected_files() -> dict[str, dict[str, str]]:
    """{task id: {path: text}}: what a file must look like after a task that is checked exactly."""
    return build_all()[3]


def write_repo(target: Path) -> str:
    """Write the project as a git repository with its history into `target`. Returns the id of HEAD."""
    files, _, commits, _ = build_all()
    head = fixtures_extra.build_repo(Path(target), commits)
    for path, text in files.items():                  # the working tree is the last commit, byte for byte
        if (Path(target) / path).read_bytes() != text.encode("utf-8"):
            raise RuntimeError(f"working tree differs: {path}")
    return head


def project_hash(files: dict[str, str]) -> str:
    h = hashlib.sha256()
    for path in sorted(files):
        h.update(path.encode("utf-8") + b"\0" + files[path].encode("utf-8") + b"\0")
    return h.hexdigest()


def write(target: Path) -> str:
    """Write the project with its git history into `target` (must be empty or missing). Returns the hash."""
    files, _ = build()
    target = Path(target)
    if target.exists() and any(target.iterdir()):
        raise SystemExit(f"target folder is not empty: {target}")
    write_repo(target)
    return project_hash(files)


def build_output(full: bool) -> str:
    """Output of tools/build.py, for facts and self-checks."""
    import subprocess
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "build.py"
        script.write_bytes(BUILD_PY.encode("utf-8"))
        return subprocess.run([sys.executable, str(script)] + (["--full"] if full else []),
                              capture_output=True, text=True, encoding="utf-8").stdout


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(USAGE)
        return 2
    if argv[0] == "--hash":
        print(project_hash(build()[0]))
        return 0
    if argv[0] == "--facts":
        files, facts = build()
        facts["hash"] = project_hash(files)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            facts["git"]["head"] = write_repo(Path(tmp) / PROJECT_NAME)
        for full in (False, True):
            text = build_output(full)
            facts["build_full" if full else "build_core"] = {
                "chars": len(text), "lines": text.count("\n"),
                "error_line": next(no for no, line in enumerate(text.split("\n"), 1) if ": error " in line)}
        print(json.dumps(facts, indent=2, ensure_ascii=False))
        return 0
    print(write(Path(argv[0])))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
