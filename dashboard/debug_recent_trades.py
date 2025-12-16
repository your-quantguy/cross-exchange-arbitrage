
import os
import sys
import glob

# Mock LOG_DIR relative to CWD (which will be dashboard/)
LOG_DIR = "../logs"

def get_latest_file(pattern):
    files = glob.glob(os.path.join(LOG_DIR, pattern))
    if not files:
        return None
    return max(files, key=os.path.getmtime)

def tail_csv(filename, n=500):
    if not filename or not os.path.exists(filename):
        return []
    try:
        with open(filename, 'r') as f:
            header_line = f.readline()
            if not header_line: return []
            fieldnames = header_line.strip().split(',')
            
            f.seek(0, 2)
            file_size = f.tell()
            avg_line_len = 150
            read_size = n * avg_line_len
            start_pos = max(len(header_line), file_size - read_size)
            f.seek(start_pos)
            if start_pos > len(header_line):
                f.readline()
            lines = f.readlines()
            data = []
            for line in lines:
                if not line.strip(): continue
                parts = line.strip().split(',')
                if len(parts) == len(fieldnames):
                    row = dict(zip(fieldnames, parts))
                    data.append(row)
            return data[-n:]
    except Exception as e:
        print(f"Error: {e}")
        return []

print("CWD:", os.getcwd())
trade_file = get_latest_file("*_trades.csv")
print("Resolved Trade File:", trade_file)

if trade_file:
    data = tail_csv(trade_file, 20)
    print("Last 3 rows:")
    for d in data[-3:]:
        print(d)
else:
    print("No trade file found!")
