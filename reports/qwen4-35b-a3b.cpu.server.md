# qwen4-35b-a3b.cpu.server

[← README](../README.md) · [all runs](index.md) · [quiz matrix](quiz.md) · [tools matrix](tools.md)

Model `qwen4-35b-a3b`, engine `llama`, device `cpu`, NPU sessions `0`, started 2026-12-09 17:55:52, finished 2026-12-09 18:09:34.

**Environment [E7](environments.md#e7)**: Kernel `6.8.0-1089-qcom`, Extra kernel args `watchdog.stop_on_reboot=0`, NPU firmware (cdsp0.mbn) `dragonwing 20260612 (restored)`, linux-firmware `20240318.git3b128b60.0ubuntu3.1`, qcom-fastrpc1 (libcdsprpc) `1.0.15+repack2`, Engine `llama.cpp`, Engine build `882eca0e0`

Raw transcript: [qwen4-35b-a3b.cpu.server.transcript.jsonl](../results/performance/transcripts/qwen4-35b-a3b.cpu.server.transcript.jsonl)

## Numbers

| Metric | Value |
|---|---|
| Load s | 12.2 |
| Cold TTFT s | 8.928 |
| Gen t/s | 5.18 |
| Prefill t/s (~1.7k tokens) | 7.94 |
| Long TTFT s | 222.464 |
| Peak RAM MB | 3412 |
| Peak pinned MB | 0 |
| Tools | 7/7 |
| Quiz | 12/12 |
| Needle | ✅ |
| JSON schema | ✅ |

## Speed prompt reply

> # How a Home Router Handles NAT, DHCP, DNS, and Its Firewall A home router is a multi-function device that combines several networking services into one box. Let's break down each function in detail. --- ## 1. NAT (Network Address Translation) ### The Problem NAT Solves Your home devices have **private IP addresses** (e.g., 192.168.1.x), which are not routable on the internet. The router translates these private addresses into the single **public IP address** assigned by your ISP, allowing all devices to share one internet connection. ### How It Works Step-by-Step **Outbound traffic (device → …

<a id="needle"></a>
## Needle

A secret code (4417) buried in a ~1.7k-token filler log; the model is asked to return it.

✅ reply: `**4417**`

<a id="tools"></a>
## Tools (7/7)

| # | Case | Prompt | Expected | Pass | Model output |
|---|---|---|---|---|---|
| <a id="tool-weather"></a>1 | weather | What's the weather in Sofia right now, in celsius? | get_weather(city=Sofia, unit=celsius) | ✅ | `get_weather({"city":"Sofia","unit":"celsius"})` |
| <a id="tool-flights"></a>2 | flights | Find me flights from London to Tokyo on 24 December 2026. | search_flights(London, Tokyo, 2026-12-24) | ✅ | `search_flights({"origin":"London","destination":"Tokyo","date":"2026-12-24"})` |
| <a id="tool-calculator"></a>3 | calculator | Use the calculator to compute 1234 * 5678. | calculator(expression has 1234 and 5678) | ✅ | `calculator({"expression":"1234 * 5678"})` |
| <a id="tool-email"></a>4 | email | Email bob@example.com with subject 'Lunch' and tell him I'm 10 minutes late. | send_email(to=bob@example.com, subject has Lunch) | ✅ | `send_email({"to":"bob@example.com","subject":"Lunch","body":"Hi Bob, I'm running about 10 minutes late for our lunch. Sorry for the delay — see you soon!"})` |
| <a id="tool-no_tool"></a>5 | no_tool | Tell me a short joke about cats. | plain text, no tool call | ✅ | Here's a short joke about cats: Why don't cats play poker in the wild? Too many cheetahs! 😸 |
| <a id="tool-parallel"></a>6 | parallel | What's the weather in Paris and in Berlin? | get_weather for both Paris and Berlin | ✅ | `get_weather({"city":"Paris"})` `get_weather({"city":"Berlin"})` |
| <a id="tool-use_result"></a>7 | use_result | What is the weather in Oslo? (then the tool result) | after tool result {temp_c: 7, light rain}: answer mentions 7 and rain, no new call | ✅ | The weather in Oslo is currently **7°C** with **light rain**. |

<a id="json"></a>
## JSON schema

Prompt: Extract the person: Maria is 34 and loves climbing, chess and baking.

✅ reply: `{ "name": "Maria", "age": 34, "hobbies": ["climbing", "chess", "baking"] }`

<a id="quiz"></a>
## Quiz (12/12)

| # | Question | Expected (regex) | Pass | Model answer |
|---|---|---|---|---|
| <a id="q1"></a>1 | What is 17 * 23? | `\b391\b` | ✅ | 17 × 23 = **391** |
| <a id="q2"></a>2 | A train leaves at 14:40 and the trip takes 2 hours 35 minutes. What time does it arrive (HH:MM)? | `17:15` | ✅ | **17:15** |
| <a id="q3"></a>3 | What is the capital of Australia? | `canberra` | ✅ | The capital of Australia is **Canberra**. |
| <a id="q4"></a>4 | How many times does the letter r appear in the word strawberry? | `\b(3\|three)\b` | ✅ | The letter **r** appears **3 times** in "strawberry": st**r**awbe**rr**y. |
| <a id="q5"></a>5 | Sort these numbers ascending: 5, 2, 9, 1 | `1\D+2\D+5\D+9` | ✅ | 1, 2, 5, 9 |
| <a id="q6"></a>6 | Alice is older than Bob. Bob is older than Carol. Who is the youngest? | `carol` | ✅ | Carol is the youngest. |
| <a id="q7"></a>7 | Translate 'good morning' into Spanish. | `buenos d[ií]as` | ✅ | "Buenos días" |
| <a id="q8"></a>8 | What number comes next: 2, 6, 12, 20, 30, ? | `\b42\b` | ✅ | **42** The pattern is n(n+1): 1×2, 2×3, 3×4, 4×5, 5×6, **6×7 = 42**. |
| <a id="q9"></a>9 | What is the chemical symbol for gold? | `\bau\b` | ✅ | The chemical symbol for gold is **Au**, derived from the Latin word *aurum*. |
| <a id="q10"></a>10 | A bat and a ball cost $1.10 in total. The bat costs $1.00 more than the ball. How many cents does the ball cost? | `\b(5\|five)\b` | ✅ | **5 cents.** The ball costs 5¢, and the bat costs $1.05 — making the difference exactly $1.00 and the total $1.10. |
| <a id="q11"></a>11 | In what year did World War II end? | `1945` | ✅ | World War II ended in **1945**. |
| <a id="q12"></a>12 | Write the word 'stressed' backwards. | `desserts` | ✅ | **desserts** |

