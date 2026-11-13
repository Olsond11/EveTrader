"""Test alert system with minimal hubs (exclude Jita - it's too large)."""
import time
from app import app, start_background_scan
from arbitrage_calculator import scan_hub_against_all, TRADE_HUBS

# Monkey-patch TRADE_HUBS to exclude Jita for testing
original_hubs = TRADE_HUBS.copy()
test_hubs = {k: v for k, v in original_hubs.items() if k != "Jita"}

# Patch the module-level TRADE_HUBS
import arbitrage_calculator
arbitrage_calculator.TRADE_HUBS = test_hubs

client = app.test_client()

print("=" * 70)
print("MINIMAL ALERT WATCHER TEST (Hek -> Amarr, Dodixie, Rens, Hek)")
print("Excluding Jita (largest hub)")
print("=" * 70)

# Start scan from Hek (smaller hub) 
print("\nStarting scan from Hek...")
started = start_background_scan(5000, "Hek")
if not started:
    print("ERROR: Could not start scan")
    exit(1)

print("Scan started. Polling for completion...")
print()

start_time = time.time()
last_percent = -1
last_message = ""

while True:
    status = client.get('/arbitrage/status').get_json()
    current_percent = status['percent']
    current_message = status['message']
    
    # Log when progress or message changes
    if current_percent != last_percent or current_message != last_message:
        elapsed = time.time() - start_time
        print(f"[{elapsed:6.1f}s] {current_percent:3d}% | {current_message}")
        last_percent = current_percent
        last_message = current_message
    
    # Check completion
    if status['status'] == 'done':
        elapsed = time.time() - start_time
        print(f"\n{'='*70}")
        print(f"SCAN COMPLETED in {elapsed:.1f}s")
        print(f"{'='*70}")
        
        if status['results_by_hub']:
            print(f"\nResults by hub: {list(status['results_by_hub'].keys())}")
            for hub, data in list(status['results_by_hub'].items())[:5]:
                outbound = len(data.get('outbound', []))
                inbound = len(data.get('inbound', []))
                print(f"  {hub}: {outbound} outbound, {inbound} inbound")
        
        print(f"\nAlerts triggered: {len(status['alerts'])}")
        if status['alerts']:
            print(f"Alert thresholds: 100k ISK net OR 5 ISK/m3")
            for alert in status['alerts'][:5]:
                direction = "→" if alert['direction'] == 'outbound' else "←"
                net = alert['net_profit']
                per_m3 = alert['profit_per_m3']
                print(f"  {alert['item_name']}: {alert['origin_hub']} {direction} {alert['destination_hub']} | {net:,.0f} ISK net | {per_m3:.2f} ISK/m3")
        
        print(f"\n{'='*70}")
        print("SUCCESS: Full end-to-end test passed!")
        print(f"{'='*70}")
        
        # Restore original hubs
        arbitrage_calculator.TRADE_HUBS = original_hubs
        break
    
    elif status['status'] == 'error':
        print(f"\nERROR: {status['message']}")
        arbitrage_calculator.TRADE_HUBS = original_hubs
        break
    
    time.sleep(1)

