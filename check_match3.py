with open('engine/planner/agent.py', 'r') as f:
    content = f.read()

# Find "Tries two-pass" and check what follows
idx = content.find('Tries two-pass')
print(f"Found 'Tries two-pass' at index {idx}")

# Print the next 200 characters
for i in range(idx, min(idx + 200, len(content))):
    ch = content[i]
    if ch == '\n':
        print(f"[{i}] \\n")
    else:
        print(f"[{i}] {ch}")
