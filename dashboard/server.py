
import http.server
import socketserver
import json
import os
import glob
import csv
import time
from datetime import datetime


import requests
import asyncio
from decimal import Decimal
from dotenv import load_dotenv

# Load env from parent directory
load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), '.env'))

# Try to import edgex_sdk, ignore if fails (will disable EdgeX API)
try:
    from edgex_sdk import Client
    EDGEX_AVAILABLE = True
except ImportError:
    EDGEX_AVAILABLE = False
    print("EdgeX SDK not found. Live EdgeX balance disabled.")

PORT = 8000
LOG_DIR = "../logs"

class DashboardHandler(http.server.SimpleHTTPRequestHandler):
    def get_live_balances(self):
        """Fetch live balances from APIs."""
        balances = {"edgex": 0.0, "lighter": 0.0}
        
        # 1. Lighter Balance (REST)
        try:
             lighter_base_url = "https://mainnet.zklighter.elliot.ai"
             account_index = os.getenv('LIGHTER_ACCOUNT_INDEX')
             if account_index:
                 url = f"{lighter_base_url}/api/v1/account"
                 params = {"by": "index", "value": int(account_index)}
                 headers = {"accept": "application/json"}
                 resp = requests.get(url, params=params, headers=headers, timeout=3)
                 if resp.status_code == 200:
                     data = resp.json()
                     if 'accounts' in data and len(data['accounts']) > 0:
                         acct = data['accounts'][0]
                         if acct.get('total_asset_value'):
                             balances['lighter'] = float(acct.get('total_asset_value'))
        except Exception as e:
            print(f"Lighter API Error: {e}")

        # 2. EdgeX Balance (SDK/Async)
        # Note: Initializing full client is heavy. 
        # Ideally, we should use a simpler REST call for balance if possible, 
        # or cache the client. For now, let's skip re-initializing client on every request 
        # if it's too slow. But server.py is short-lived or low traffic usually.
        if EDGEX_AVAILABLE and os.getenv('EDGEX_API_KEY'):
             # TODO: Implement lightweight EdgeX check if needed.
             # EdgeX usually requires deep signing which is handled by SDK.
             # Initializing SDK takes time. For this MVP, we might skip live EdgeX 
             # if it adds too much latency, or use the last CSV value.
             pass
             
        return balances

    def do_GET(self):
        if self.path == '/api/stats':
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            
            stats = self.get_stats()
            self.wfile.write(json.dumps(stats).encode())
            return

        if self.path == '/api/balance_history':
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            
            history = self.get_balance_history()
            self.wfile.write(json.dumps(history).encode())
            return
        else:
            # Serve static files from current directory
            return http.server.SimpleHTTPRequestHandler.do_GET(self)

    def get_latest_file(self, pattern):
        files = glob.glob(os.path.join(LOG_DIR, pattern))
        if not files:
            return None
        return max(files, key=os.path.getmtime)

    def tail_csv(self, filename, n=500):
        if not filename or not os.path.exists(filename):
            return []
        
        try:
            with open(filename, 'r') as f:
                # 1. Read Header
                header_line = f.readline()
                if not header_line: return []
                fieldnames = header_line.strip().split(',')
                
                # 2. Seek to end
                f.seek(0, 2)
                file_size = f.tell()
                
                # 3. Estimate bytes to read (avg 150 bytes per line safe estimate)
                avg_line_len = 150
                read_size = n * avg_line_len
                
                # Ensure we don't seek past start (minus header length)
                start_pos = max(len(header_line), file_size - read_size)
                f.seek(start_pos)
                
                # 4. Discard partial line if we seeked
                if start_pos > len(header_line):
                    f.readline()
                
                # 5. Read remaining lines
                lines = f.readlines()
                
                # 6. Parse with DictReader
                # We can manually map since we have fieldnames
                data = []
                for line in lines:
                    if not line.strip(): continue
                    parts = line.strip().split(',')
                    # Basic protection against malformed lines
                    if len(parts) == len(fieldnames):
                        row = dict(zip(fieldnames, parts))
                        data.append(row)
                
                return data[-n:] # Return exact N asked (in case we read more)
                
        except Exception as e:
            print(f"Error reading {filename}: {e}")
            return []

    def match_trades(self, trade_rows):
        """matches raw trade rows into arbitrage pairs using group_id"""
        groups = {}
        
        # Group trades by ID
        for row in trade_rows:
            gid = row.get('group_id')
            if not gid:
                continue
                
            if gid not in groups:
                groups[gid] = []
            groups[gid].append(row)
            
        pairs = []
        
        # Process groups
        for gid, trades in groups.items():
            if len(trades) < 2:
                # Incomplete pair, skip or showing 'pending'
                continue
                
            # Sort by timestamp to be sure (though execution order matters)
            # Find EdgeX and Lighter trades
            ex_trade = next((t for t in trades if 'edgex' in t['exchange'].lower()), None)
            lt_trade = next((t for t in trades if 'lighter' in t['exchange'].lower()), None)
            
            if ex_trade and lt_trade:
                try:
                    ex_price = float(ex_trade['price'])
                    ex_qty = float(ex_trade['quantity'])
                    lt_price = float(lt_trade['price'])
                    lt_qty = float(lt_trade['quantity'])
                    
                    # Use logged fee if available
                    fee = float(ex_trade.get('fee', 0)) + float(lt_trade.get('fee', 0))
                    
                    # Fallback fee calculation if log is old format (just in case)
                    if fee == 0:
                         fee = (ex_price * ex_qty) * 0.00014

                    side = ex_trade['side'].lower()
                    
                    if side == 'buy':
                        # Long Arb: Buy EdgeX, Sell Lighter
                        spread = lt_price - ex_price
                        pnl = (lt_price * lt_qty) - (ex_price * ex_qty) - fee
                        arb_type = "Long Arb"
                    else:
                        # Short Arb: Sell EdgeX, Buy Lighter
                        spread = ex_price - lt_price
                        pnl = (ex_price * ex_qty) - (lt_price * lt_qty) - fee
                        arb_type = "Short Arb"

                    pairs.append({
                        "timestamp": lt_trade['timestamp'],
                        "type": arb_type,
                        "spread": spread,
                        "pnl": pnl,
                        "quantity": min(ex_qty, lt_qty),
                        "fee": fee
                    })
                except Exception as e:
                    print(f"Error processing group {gid}: {e}")
                    
        # Sort by timestamp descending
        pairs.sort(key=lambda x: x['timestamp'])
        return pairs



    def get_balance_history(self):
        """Read full balance history from CSV."""
        balance_file = os.path.join(LOG_DIR, "edgex_BTC_balance.csv")
        history = []
        
        if not os.path.exists(balance_file):
            print(f"Balance file not found at: {balance_file}")
            return []
            
        try:
            with open(balance_file, 'r') as f:
                reader = csv.DictReader(f)
                count = 0
                for row in reader:
                    try:
                        ts = row.get('timestamp')
                        ex_bal = float(row.get('edgex_balance', 0))
                        lt_bal = float(row.get('lighter_balance', 0))
                        
                        total = ex_bal + lt_bal
                        
                        # User Request: Filter out old data (before ~1716)
                        # Let's filter anything clearly incomplete/initial (< 1700)
                        if total < 1700:
                            continue

                        if total > 0:
                            history.append({
                                'x': ts,
                                'y': total
                            })
                        count += 1
                    except Exception as e:
                        print(f"Row parse error: {e}")
                        continue
                        
                # Calculate Percentage Change (Cumulative Return)
                if history:
                    # Sort by timestamp
                    history.sort(key=lambda k: k['x']) 
                    
                    base_val = history[0]['y']
                    for point in history:
                        if base_val > 0:
                            point['pct'] = ((point['y'] - base_val) / base_val) * 100
                        else:
                            point['pct'] = 0.0
                            
        except Exception as e:
            print(f"Error reading balance history: {e}")
            
        print(f"Balance History Loaded: {len(history)} points")
        return history

    def get_stats(self):
        """Calculate dashboard statistics."""
        bbo_file = self.get_latest_file("*_bbo_data.csv")
        trade_file = self.get_latest_file("*_trades.csv")
        
        # 1. 24h Stats Calculation (Cached)
        stats_24h = self.get_24h_max_spreads(bbo_file)
        
        # 2. Latest Spread & Chart Data
        current_spread = {"short": 0, "long": 0}
        chart_data = {"labels": [], "spread": [], "long_threshold": [], "short_threshold": []}
        
        if bbo_file:
            data = self.tail_csv(bbo_file, 800) # Last 800 points for chart
            if data:
                last_row = data[-1]
                try:
                    current_spread = {
                        "short": float(last_row.get('short_maker_spread', 0)),
                        "long": float(last_row.get('long_maker_spread', 0))
                    }
                    
                    # Prepare Chart Data
                    for row in data:
                        # Send Full ISO Timestamp for client-side TZ conversion
                        try:
                           s_val = float(row.get('short_maker_spread', 0))
                           l_val = float(row.get('long_maker_spread', 0))

                           # FILTER OUTLIERS (Extreme values break the chart scaling)
                           if abs(s_val) > 5000 or abs(l_val) > 5000:
                               continue

                           chart_data["labels"].append(row['timestamp'])
                           
                           ex_mid = (float(row.get('maker_bid',0)) + float(row.get('maker_ask',0))) / 2
                           lt_mid = (float(row.get('lighter_bid',0)) + float(row.get('lighter_ask',0))) / 2
                           
                           # Use mid-price diff for visual timeline
                           chart_data["spread"].append(ex_mid - lt_mid)
                           
                           # SHOW REAL SPREAD OPPORTUNITIES instead of Thresholds
                           # short_maker_spread = EdgeX Ask - Lighter Ask
                           # chart_data["short_threshold"].append(s_val)
                           # # long_maker_spread = Lighter Bid - EdgeX Bid
                           # chart_data["long_threshold"].append(l_val)
                           
                           # Store raw values for smoothing
                           chart_data["spread"].append(ex_mid - lt_mid)
                           chart_data["short_threshold"].append(s_val)
                           chart_data["long_threshold"].append(l_val)
                        except:
                           pass
                        
                    # APPLY SMOOTHING (Simple Moving Average)
                    # Window size = 5 (approx 5 seconds)
                    window = 5
                    def smooth(data, w):
                        if len(data) < w: return data
                        smoothed = []
                        for i in range(len(data)):
                            start = max(0, i - w + 1)
                            end = i + 1
                            slice_data = data[start:end]
                            smoothed.append(sum(slice_data) / len(slice_data))
                        return smoothed

                    chart_data["spread"] = smooth(chart_data["spread"], window)
                    # Keep thresholds RAW to capture spikes for strategy verification
                    # chart_data["short_threshold"] = smooth(chart_data["short_threshold"], window)
                    # chart_data["long_threshold"] = smooth(chart_data["long_threshold"], window)

                        
                except Exception as e:
                    print(f"Error parsing last row: {e}")

        # 3. Realized PnL (24h) and Recent Trades
        recent_arbs = []
        realized_pnl_24h = 0.0
        
        if trade_file:
            # Read last 2000 trades for PnL calc (increased from 200 to cover full 24h)
            trades = self.tail_csv(trade_file, 2000) 
            
            now = time.time()
            cutoff = now - 86400
            
            # Group trades by ID first for accurate PnL
            groups = {}
            for t in trades:
                gid = t.get('group_id', 'unknown')
                if gid not in groups:
                    groups[gid] = []
                groups[gid].append(t)
            
            # Calculate 24h PnL from matched groups
            realized_pnl_24h = 0.0
            recent_arbs = []
            
            # Iterate all groups
            for gid, g_trades in groups.items():
                if not g_trades: continue
                
                # Check timestamp of first trade in group
                t0_str = g_trades[0].get('timestamp', '')
                try:
                    # Basic 24h filter check
                    # If parsing fails, we might include it if it's in the tail(200) anyway, 
                    # but let's try to be time-accurate if possible.
                    if 'T' in t0_str:
                         # 2025-12-15T...
                         ts_obj = datetime.fromisoformat(t0_str.replace("Z", "+00:00"))
                         if ts_obj.timestamp() < cutoff:
                             continue # Too old
                except:
                     pass # If parse fails, assume it is recent since it is in tail(200)

                # Calculate Group PnL and Spread
                group_pnl = 0.0
                total_size = 0.0
                
                sum_buy_cost = 0.0
                sum_buy_qty = 0.0
                sum_sell_rev = 0.0
                sum_sell_qty = 0.0
                
                for t in g_trades:
                    try:
                        qty = float(t.get('quantity', 0))
                        price = float(t.get('price', 0))
                        fee = float(t.get('fee', 0))
                        side = t.get('side', '').lower()
                        
                        total_size += qty
                        
                        if side in ['buy', 'long']:
                            group_pnl -= (price * qty)
                            sum_buy_cost += (price * qty)
                            sum_buy_qty += qty
                        else:
                            group_pnl += (price * qty)
                            sum_sell_rev += (price * qty)
                            sum_sell_qty += qty
                        
                        group_pnl -= fee
                    except:
                        pass
                
                # Add to Total Realized PnL
                realized_pnl_24h += group_pnl
                
                # Calculate Effective Spread
                # Spread = Avg Sell Price - Avg Buy Price
                avg_sell = (sum_sell_rev / sum_sell_qty) if sum_sell_qty > 0 else 0
                avg_buy = (sum_buy_cost / sum_buy_qty) if sum_buy_qty > 0 else 0
                realized_spread = avg_sell - avg_buy if (avg_sell and avg_buy) else 0

                try:
                    # Determine Trade Type (Long vs Short)
                    # Look for EdgeX trade
                    arb_type = "Arb"
                    for t_detail in g_trades:
                        if 'edgex' in t_detail.get('exchange', '').lower():
                            side = t_detail.get('side', '').lower()
                            if side == 'buy':
                                arb_type = "Long"
                            elif side == 'sell':
                                arb_type = "Short"
                            break

                    arb = {
                        "timestamp": t0_str,
                        "side": arb_type,
                        "spread": f"{realized_spread:.2f}",
                        "size": f"{total_size/2:.4f}",
                        "pnl": f"{group_pnl:.4f}",
                        "details": g_trades
                    }
                    recent_arbs.append(arb)
                except:
                    pass

            # Keep only last 10 for display
            recent_arbs = recent_arbs[-10:]
            # Reverse for display (Newest top)
            recent_arbs.reverse()

        # Extract Current Config from Last BBO
        current_config = {"short": 0, "long": 0}
        # Determine System Status
        # "connected" previously just meant file exists. 
        # Now we want: ONLINE (Recent data), STALE (Data exists but old), OFFLINE (No file)
        system_status = "OFFLINE"
        last_update_ts = 0
        
        if bbo_file: 
             # Re-read the last line safely to get actual configuration
             # We can't use chart_data because I repurposed those fields for Spreads on the chart.
             try:
                 data = self.tail_csv(bbo_file, 1)
                 if data:
                     last = data[-1]
                     current_config["short"] = float(last.get('short_maker_threshold', 0))
                     current_config["long"] = float(last.get('long_maker_threshold', 0))
                     
                     # Check freshness
                     # existing timestamp is ISO string presumably
                     ts_str = last.get('timestamp')
                     if ts_str:
                         # Parse ISO roughly
                         # Python's fromisoformat handles '2025-12-15T...'
                         try:
                            # Handle Z or +00:00
                            dt = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
                            last_update_ts = dt.timestamp()
                            time_diff = time.time() - last_update_ts
                            
                            if time_diff < 30: # 30 seconds tolerance
                                system_status = "ONLINE"
                            else:
                                system_status = "STALE"
                         except:
                            system_status = "ONLINE" # Fallback if parsing fails but file read ok
             except:
                 pass

        # 4. Get Balances (Try Live First, Fallback to CSV)
        latest_balances = {"edgex": 0.0, "lighter": 0.0, "total": 0.0}
        
        # Live fetch
        live_bal = self.get_live_balances()
        if live_bal['lighter'] > 0:
            latest_balances['lighter'] = live_bal['lighter']
            
        # CSV Fallback / EdgeX Logic
        balance_file = self.get_latest_file("*_balance.csv")
        if balance_file:
            bal_data = self.tail_csv(balance_file, 1)
            if bal_data:
                row = bal_data[-1]
                # If live fetch failed or is 0, use CSV
                if latest_balances['lighter'] == 0:
                    latest_balances['lighter'] = float(row.get('lighter_balance', 0))
                
                # Assume CSV EdgeX is "good enough" for now or until SDK integ is tuned
                latest_balances['edgex'] = float(row.get('edgex_balance', 0))
                
        latest_balances['total'] = latest_balances['edgex'] + latest_balances['lighter']

        return {
            "chart_data": chart_data,
            "current_spread": current_spread,
            "recent_trades": recent_arbs,
            "balances": latest_balances, # Use constructed balances
            "stats_24h": stats_24h,
            "connected": bool(bbo_file),
            "current_config": current_config,
            "system_status": system_status,
            "last_update_ts": last_update_ts
        }

    def get_latest_balances(self):
        """Get latest balance from balance csv."""
        balance_file = self.get_latest_file("*_balance.csv")
        if not balance_file:
            return None
        
        try:
            data = self.tail_csv(balance_file, 1)
            if data and len(data) > 0:
                latest = data[-1]
                return {
                    "edgex": float(latest.get('edgex_balance', 0)),
                    "lighter": float(latest.get('lighter_balance', 0))
                }
        except Exception:
            pass
        return None

    _cache_24h_stats = None
    _last_calc_time = 0

    def get_24h_max_spreads(self, bbo_file):
        """Calculate max spreads in last 24h (Cached)."""
        now = time.time()
        if self._cache_24h_stats and (now - self._last_calc_time < 60):
            return self._cache_24h_stats

        if not bbo_file:
             return {"max_edgex_premium": 0, "max_lighter_premium": 0}

        try:
            # Read last ~100k lines (approx 24h at 1s interval)
            # 1 day = 86400 seconds. 
            data = self.tail_csv(bbo_file, 90000) 
            
            max_edgex_prem = 0.0
            max_lighter_prem = 0.0
            short_spreads = []
            long_spreads = []
            
            # 24h window check
            cutoff = now - 86400

            for row in data:
                try:
                    # Use logged spreads directly. 
                    # s_spread = short_maker_spread = EdgeX Ask - Lighter Ask (EdgeX Premium)
                    # l_spread = long_maker_spread  = Lighter Bid - EdgeX Bid (Lighter Premium)
                    
                    s_spread = float(row.get('short_maker_spread', -9999))
                    l_spread = float(row.get('long_maker_spread', -9999))
                    
                    # Filter invalid/init data
                    if s_spread < -1000 or s_spread > 50000: continue
                    if l_spread < -1000 or l_spread > 50000: continue
                    
                    if s_spread > max_edgex_prem:
                        max_edgex_prem = s_spread
                    
                    if l_spread > max_lighter_prem:
                        max_lighter_prem = l_spread
                        
                    if s_spread > 0: short_spreads.append(s_spread)
                    if l_spread > 0: long_spreads.append(l_spread)

                except Exception:
                    continue
            
            # Calculate Percentiles for Extreme cases
            def get_percentile(data, p):
                if not data: return 0
                data.sort()
                k = (len(data) - 1) * p
                f = int(k)
                if f + 1 < len(data):
                    return data[f] * (1-(k-f)) + data[f+1] * (k-f)
                return data[f]
            
            s_99 = get_percentile(short_spreads[:], 0.99)
            l_99 = get_percentile(long_spreads[:], 0.99)

            # --- Calculate Optimal Settings (Grid Search) ---
            # Estimate Costs dynamically
            # Fee assumption: 
            # EdgeX Maker (-0.005% or similar) + Lighter Taker (0.05%?) + Gas/Slip
            # Let's assume Net Effective Cost = 0.05% of Price (Conservative)
            # Price ~ 90k -> $45 Cost Basis.
            
            avg_price = 90000
            if data:
                 try: 
                     avg_price = float(data[-1].get('maker_ask', 90000))
                 except: pass
            
            COST_BASIS = avg_price * 0.0006 # 0.06% (e.g. $54 at 90k)
            
            best_profit = -99999
            best_s = 20
            best_l = 20

            # Prepare data for simulation
            # Optimization: Filter out points that will never trigger thresholds (s < 20 and l < 20)
            # This drastically reduces loop iterations for the grid search.
            min_thresh_search = 20
            sim_data = [] 
            full_sim_data = [] # For conservative check which might be < 20
            
            for row in data:
                try:
                    s = float(row.get('short_maker_spread', -999))
                    l = float(row.get('long_maker_spread', -999))
                    
                    full_sim_data.append((s, l))
                    
                    # Only keep significant data points for Grid Search
                    if s > min_thresh_search or l > min_thresh_search:
                        sim_data.append((s, l))
                except:
                    pass
            
            # If no significant data, standard fallback
            if not sim_data:
                pass

            # --- Helper: Simulation ---
            def run_simulation(s_thresh, l_thresh, cost_basis, data_source):
                cycles = 0
                state = "NEUTRAL"
                profit_per_cycle = (s_thresh + l_thresh - cost_basis)
                
                # If per-cycle profit is too low, don't bother simulating
                if profit_per_cycle < 1: 
                    return 0, 0

                for s_val, l_val in data_source:
                     if state == "NEUTRAL":
                         if s_val > s_thresh: state = "SHORT"
                         elif l_val > l_thresh: state = "LONG"
                     elif state == "SHORT":
                         if l_val > l_thresh:
                             cycles += 1
                             state = "NEUTRAL"
                     elif state == "LONG":
                         if s_val > s_thresh:
                             cycles += 1
                             state = "NEUTRAL"
                
                total_profit = cycles * profit_per_cycle
                return cycles, total_profit

            # Search range for GRID SEARCH (Optimal = Max Total Profit)
            # We also track Conservative = Max Average Profit Per Trade
            
            best_avg_profit = -9999
            best_con_s = 60 # defaults
            best_con_l = 60

            for s_thresh in range(20, 160, 5):
                for l_thresh in range(20, 160, 5):
                    
                    if s_thresh > max_edgex_prem and l_thresh > max_lighter_prem:
                        continue
                        
                    cycles, total_profit = run_simulation(s_thresh, l_thresh, COST_BASIS, sim_data)
                    
                    # Track Optimal (Max Total Profit)
                    if total_profit > best_profit:
                        best_profit = total_profit
                        best_s = s_thresh
                        best_l = l_thresh

                    # Track Conservative (Max Avg Profit per Trade)
                    # Minimum 1 cycle to be valid
                    if cycles > 0:
                        avg_profit = total_profit / cycles
                        if avg_profit > best_avg_profit:
                            best_avg_profit = avg_profit
                            best_con_s = s_thresh
                            best_con_l = l_thresh

            # Calculate Conservative Stats using the found params
            con_cycles, con_profit = run_simulation(best_con_s, best_con_l, COST_BASIS, full_sim_data)

            # Re-calc optimal cycles for the stored best params to be safe (and get correct cycles count)
            opt_cycles, opt_profit = run_simulation(best_s, best_l, COST_BASIS, sim_data)

            self._cache_24h_stats = {
                "max_edgex_premium": max_edgex_prem,
                "max_lighter_premium": max_lighter_prem,
                "rec_optimal": {
                    "short": best_s, "long": best_l, 
                    "profit": opt_profit, 
                    "cycles": opt_cycles
                },
                "rec_conservative": {
                    "short": best_con_s, "long": best_con_l,
                    "profit": con_profit,
                    "cycles": con_cycles
                }
            }
            
            self._last_calc_time = now
            return self._cache_24h_stats

        except Exception as e:
            print(f"Error calcing 24h stats: {e}")
            return None

if __name__ == "__main__":
    # Change into dashboard directory so it serves index.html correctly
    os.chdir(os.path.dirname(os.path.abspath(__file__)))
    
    with socketserver.TCPServer(("", PORT), DashboardHandler) as httpd:
        print(f"Serving dashboard at http://localhost:{PORT}")
        print("Press Ctrl+C to stop")
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
