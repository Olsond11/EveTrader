"""Test the alert watcher and scan system end-to-end."""
import time
import threading
from app import (
    app, 
    start_background_scan,
    SCAN_PROGRESS,
    SCAN_RESULTS,
    ALERTS,
    ALERT_THRESHOLD_NET_PROFIT,
    ALERT_THRESHOLD_PROFIT_PER_M3,
)


def test_scan_completes_and_status_updates():
    """Verify that a full scan runs and progress is tracked."""
    client = app.test_client()
    
    # Start a scan
    print("\n=== Starting scan on Jita ===")
    started = start_background_scan(5000, "Jita")
    assert started is True, "Scan should start"
    
    # Poll for completion
    max_wait = 600  # 10 minutes max (ESI API is slow)
    start_time = time.time()
    last_progress = -1
    
    while time.time() - start_time < max_wait:
        status = client.get('/arbitrage/status').get_json()
        current_progress = status['percent']
        
        # Log progress when it changes
        if current_progress != last_progress:
            elapsed = time.time() - start_time
            print(f"[{elapsed:6.1f}s] {current_progress:3d}% | {status['message']}")
            last_progress = current_progress
        
        # Check if done
        if status['status'] == 'done':
            elapsed = time.time() - start_time
            print(f"\n[COMPLETE in {elapsed:.1f}s]")

            
            # Verify results exist
            assert status['results_by_hub'] is not None, "Results should be populated"
            hub_count = len(status['results_by_hub'])
            print(f"  Hubs scanned: {hub_count}")
            
            # Check for alerts
            print(f"  Alerts triggered: {len(status['alerts'])}")
            if status['alerts']:
                print(f"  Alert thresholds: {ALERT_THRESHOLD_NET_PROFIT:,.0f} ISK net, {ALERT_THRESHOLD_PROFIT_PER_M3} ISK/m3")
                for alert in status['alerts'][:3]:
                    print(f"    - {alert['item_name']}: {alert['net_profit']:,.0f} ISK")
            
            return True
        
        elif status['status'] == 'error':
            print(f"ERROR: {status['message']}")
            return False
        
        time.sleep(2)
    
    print(f"ERROR: Scan did not complete within {max_wait}s")
    return False


def test_arbitrage_page_renders():
    """Verify the arbitrage page loads with the new alert UI."""
    client = app.test_client()
    
    response = client.get('/arbitrage')
    assert response.status_code == 200, "Page should load"
    html = response.get_data(as_text=True)
    
    # Check for key elements
    checks = {
        "Trade Hub Arbitrage Scanner": "Page title",
        "alert-container": "Alert container element",
        "renderAlerts": "Alert rendering function",
    }
    
    missing = [desc for text, desc in checks.items() if text not in html]
    if missing:
        print(f"  Missing: {', '.join(missing)}")
        return False
    
    print("[PASS] Arbitrage page renders with alert UI")
    return True


def test_status_api_includes_alerts():
    """Verify /arbitrage/status returns alerts in the JSON."""
    client = app.test_client()
    
    status = client.get('/arbitrage/status').get_json()
    
    required_keys = {
        "status": "Scan status",
        "percent": "Progress percent",
        "results_by_hub": "Result data",
        "alerts": "Alerts list"
    }
    
    missing = [desc for key, desc in required_keys.items() if key not in status]
    if missing:
        print(f"  Missing keys: {', '.join(missing)}")
        return False
    
    print(f"[PASS] Status API includes alerts: {len(status['alerts'])} alerts")
    return True


if __name__ == "__main__":
    print("=" * 70)
    print("ALERT WATCHER SYSTEM TEST")
    print("=" * 70)
    
    results = []
    
    print("\n[Test 1] Arbitrage page renders")
    results.append(test_arbitrage_page_renders())
    
    print("\n[Test 2] Status API includes alerts")
    results.append(test_status_api_includes_alerts())
    
    print("\n[Test 3] Full scan with alerts (this may take 30-60+ seconds)")
    results.append(test_scan_completes_and_status_updates())
    
    print("\n" + "=" * 70)
    passed = sum(results)
    total = len(results)
    print(f"RESULTS: {passed}/{total} tests passed")
    print("=" * 70)
    
    if passed == total:
        print("\n[SUCCESS] All systems working! Ready for production testing.")
    else:
        print("\n[FAILURE] Some tests failed. Review above for details.")
