#!/usr/bin/env python
"""Test Best Buy scraper matching with real product data collected from Best Buy searches."""

import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), 'backend'))

from scrapers.bestbuy import BestBuyScraper

# Real products found on Best Buy (collected via WebFetch on 2026-08-04)
BESTBUY_REAL_PRODUCTS = [
    # Search "MOZA RACING" page 1
    {"title": "Moza Racing - R5 Direct Drive Sim Racing Bundle with 5.5Nm of force for Windows (Pedals, Wheelbase, & Steering Wheel) - Black", "price": 399.99, "url": "https://www.bestbuy.com/product/moza-racing-r5-direct-drive-sim-racing-bundle-with-5-5nm-of-force-for-windows-pedals-wheelbase-steering-wheel-black/J3R84PHT5S/sku/6622076", "sku": "6622076", "in_stock": True},
    {"title": "Moza Racing - CRP2 Load Cell Sim Racing Pedals (Accelerator & Brake) for Windows - Black", "price": 369.99, "url": "https://www.bestbuy.com/product/moza-racing-crp2-load-cell-sim-racing-pedals-accelerator-brake-for-windows-black/J3R84PHWLC/sku/6633134", "sku": "6633134", "in_stock": True},
    {"title": "Moza Racing - R3 Direct Drive Sim Racing Bundle with 3.9Nm of force for Windows (Pedals, Wheelbase, Wheel) - Black", "price": 279.99, "url": "https://www.bestbuy.com/product/moza-racing-r3-direct-drive-sim-racing-bundle-with-3-9nm-of-force-for-windows-pedals-wheelbase-wheel-black/J3R84PHW67/sku/6633117", "sku": "6633117", "in_stock": True},
    {"title": "Moza Racing - SRP2 Load Cell Sim Racing Pedals (Throttle & Brake) for Windows and Xbox", "price": 149.99, "url": "https://www.bestbuy.com/product/moza-racing-srp2-load-cell-sim-racing-pedals-throttle-brake-for-windows-and-xbox/J3R84PHKCL/sku/6674343", "sku": "6674343", "in_stock": True},
    # Search "MOZA RACING" page 2
    {"title": "Moza Racing - SR-P Lite Sim Racing Pedal Performance Kit for Windows", "price": 29.99, "url": "...", "sku": "6644604", "in_stock": True},
    {"title": "Moza Racing - FSR V2 Formula Sim Racing Steering Wheel for Windows - Black", "price": 649.99, "url": "...", "sku": "6644616", "in_stock": True},
    {"title": "Moza Racing - Digital Dashboard Sim Racing Screen for Windows", "price": 199.99, "url": "...", "sku": "6644623", "in_stock": True},
    {"title": "Moza Racing - ES Formula Sim Racing Wheel Mod for Windows", "price": 39.99, "url": "...", "sku": "6644608", "in_stock": True},
    # Search "MOZA RACING" page 3
    {"title": "Moza Racing - mBooster Active Sim Racing Pedal for Windows", "price": 799.99, "url": "...", "sku": "6644625", "in_stock": True},
    {"title": "Moza Racing - Lamboghini Revuelto Sim Racing Steering Wheel for Windows - Black", "price": 399.99, "url": "...", "sku": "6674340", "in_stock": True},
    {"title": "Moza Racing - Active Grip Sim Racing Shifter Knob for Windows", "price": 39.99, "url": "...", "sku": "6644629", "in_stock": True},
    {"title": "Moza Racing - Paddle add-on kit for CS PRO Sim Racing Steering Wheel for Windows", "price": 45.99, "url": "...", "sku": "6670130", "in_stock": True},
    # Search "MOZA" page 1 (unique only)
    {"title": "Moza Racing - KS Sim Racing GT Style Steering Wheel for Windows - Black", "price": 229.99, "url": "...", "sku": "6633121", "in_stock": True},
    # Search "MOZA" page 2 (unique only)
    {"title": "Moza Racing - CRP2 Sim Racing Pedal Performance Kit for Windows", "price": 19.99, "url": "...", "sku": "6644619", "in_stock": True},
    {"title": "Moza Racing - SRP2 Sim Racing Load Cell Clutch Pedal for Windows", "price": 45.99, "url": "...", "sku": "6674344", "in_stock": True},
    {"title": "Moza Racing - MRP Flight Sim Rudder Pedals for Windows", "price": 349.99, "url": "...", "sku": "6670120", "in_stock": True},
    {"title": "Moza Racing - AB9 FFB Flight Sim Stick Base for Windows", "price": 499.99, "url": "...", "sku": "6644614", "in_stock": True},
    # Search "MOZA" page 3 (unique only)
    {"title": "Moza Racing - Truck Simulator Sim Racing Bundle for Windows (Pedals, Wheelbase, & Steering Wheel) - Black", "price": 499.99, "url": "...", "sku": "6644622", "in_stock": True},
    {"title": "Moza Racing - AY210 Flight Sim Yoke Force Feedback Base for Windows", "price": 699.99, "url": "...", "sku": "6644630", "in_stock": True},
    {"title": "Moza Racing - R21 Ultra Direct Drive Sim Racing Wheelbase for Windows", "price": 699.99, "url": "...", "sku": "6670125", "in_stock": True},
    {"title": "Moza Racing - MTLP Flight Sim Panel for Windows", "price": 149.99, "url": "...", "sku": "6644628", "in_stock": True},
    # Search "MOZA R9" (unique only)
    {"title": "Moza Racing - R9 V3 Direct Drive Sim Racing Wheelbase for Windows - Black", "price": 329.99, "url": "https://www.bestbuy.com/product/moza-racing-r9-v3-direct-drive-sim-racing-wheelbase-for-windows-black/J3R84PHWHV/sku/6633124", "sku": "6633124", "in_stock": True},
    {"title": "Moza Racing - R12 V2 Direct Drive Sim Racing Wheelbase for Windows - Black", "price": 429.99, "url": "...", "sku": "6633122", "in_stock": True},
]

# Our products that should match
OUR_PRODUCTS = [
    {"code": "RS11", "name": "MOZA R3 Direct Drive Racing Bundle", "msrp": 299.0, "status": "Active"},
    {"code": "RS12", "name": "MOZA R5 Direct Drive Racing Bundle", "msrp": 449.0, "status": "Active"},
    {"code": "RS13", "name": "MOZA R9 Direct Drive Wheel Base", "msrp": 399.0, "status": "Active"},
    {"code": "RS14", "name": "MOZA R12 Direct Drive Wheel Base", "msrp": 499.0, "status": "Active"},
    {"code": "RS15", "name": "MOZA R16 Direct Drive Wheel Base", "msrp": 699.0, "status": "Active"},
    {"code": "RS16", "name": "MOZA R21 Direct Drive Wheel Base", "msrp": 799.0, "status": "Active"},
    {"code": "RS31", "name": "MOZA CRP2 Load Cell Pedals", "msrp": 399.0, "status": "Active"},
    {"code": "RS32", "name": "MOZA SRP2 Load Cell Pedals", "msrp": 179.0, "status": "Active"},
    {"code": "RS41", "name": "MOZA KS Steering Wheel", "msrp": 249.0, "status": "Active"},
    {"code": "RS42", "name": "MOZA FSR Formula Steering Wheel", "msrp": 699.0, "status": "Active"},
    {"code": "RS51", "name": "MOZA ES Steering Wheel", "msrp": 49.0, "status": "Active"},
    {"code": "AS001", "name": "MOZA AB9 Flight Stick Base", "msrp": 499.0, "status": "Active"},
    {"code": "AS002", "name": "MOZA MRP Rudder Pedals", "msrp": 349.0, "status": "Active"},
]

# Expected matches
EXPECTED = {
    "RS11": ("R3", 279.99),
    "RS12": ("R5", 399.99),
    "RS13": ("R9", 329.99),
    "RS14": ("R12", 429.99),
    "RS16": ("R21", 699.99),
    "RS31": ("CRP2", 369.99),
    "RS32": ("SRP2", 149.99),
    "RS41": ("KS", 229.99),
    "RS42": ("FSR", 649.99),
    "RS51": ("ES", 39.99),
    "AS001": ("AB9", 499.99),
    "AS002": ("MRP", 349.99),
}

def run_test():
    scraper = BestBuyScraper.__new__(BestBuyScraper)
    scraper.products = OUR_PRODUCTS

    print("=" * 70)
    print("Best Buy Scraper Matching Test (v3 — multi-search)")
    print("=" * 70)
    print(f"Best Buy products in catalog: {len(BESTBUY_REAL_PRODUCTS)}")
    print(f"Our products to match: {len(OUR_PRODUCTS)}")
    print()

    passed = 0
    failed = 0
    no_match_expected = {"RS15": "R16"}  # R16 not on Best Buy

    for product in OUR_PRODUCTS:
        code = product['code']
        matched = scraper._match_product(product, BESTBUY_REAL_PRODUCTS)

        if code in EXPECTED:
            model, expected_price = EXPECTED[code]
            if matched:
                title = matched.get('title', '')
                price = matched.get('price')
                # Verify the correct model was matched
                if model.lower() in title.lower() and price == expected_price:
                    print(f"  ✅ {code} ({product['name'][:35]}) → {title[:50]} @ ${price}")
                    passed += 1
                elif model.lower() in title.lower():
                    print(f"  ⚠️  {code} → Correct model ({model}) but wrong price: ${price} vs expected ${expected_price}")
                    failed += 1
                else:
                    print(f"  ❌ {code} → Wrong match: {title[:50]} (expected {model})")
                    failed += 1
            else:
                print(f"  ❌ {code} ({product['name'][:35]}) → NO MATCH (expected {model} @ ${expected_price})")
                failed += 1
        elif code in no_match_expected:
            model = no_match_expected[code]
            if matched:
                print(f"  ⚠️  {code} → Matched but shouldn't have: {matched.get('title', '')[:50]} (R16 not on Best Buy)")
                failed += 1
            else:
                print(f"  ✅ {code} ({product['name'][:35]}) → Correctly NO MATCH ({model} not on Best Buy)")
                passed += 1
        else:
            if matched:
                print(f"  ℹ️  {code} → Matched: {matched.get('title', '')[:50]} @ ${matched.get('price')}")
            else:
                print(f"  ℹ️  {code} → No match")

    print()
    print(f"Results: {passed} passed, {failed} failed out of {len(EXPECTED) + len(no_match_expected)} expected")
    print("=" * 70)

    # Also test dedup
    print("\nDedup test:")
    seen_skus = set()
    unique = []
    for p in BESTBUY_REAL_PRODUCTS:
        sku = p.get('sku', '')
        if sku and sku not in seen_skus:
            seen_skus.add(sku)
            unique.append(p)
    print(f"  Input: {len(BESTBUY_REAL_PRODUCTS)} products → After dedup: {len(unique)} unique")
    # There should be no duplicates in our test data
    assert len(unique) == len(BESTBUY_REAL_PRODUCTS), "Unexpected duplicates in test data!"
    print("  ✅ No duplicates found (as expected)")

    return failed == 0

if __name__ == '__main__':
    success = run_test()
    sys.exit(0 if success else 1)
