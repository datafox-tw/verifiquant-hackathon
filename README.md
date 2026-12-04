# VerifiQuant：讓 AI 只在會改變答案的地方，停下來問你

**2026 臺大 × 華南 金融科技黑客松 · 賽道二 AI for Trust & Safety（AI 金融信任與安全）**

[▶ 線上 demo](https://verifiquant.com/hackathon) ·
[3 分鐘介紹影片（YouTube）](https://www.youtube.com/watch?v=Jbc00TreqEU) ·
[一頁簡報（PDF）](media/verifiquant_onepager.pdf) ·
[影片 MP4 檔](media/verifiquant_hackathon.mp4)

![VerifiQuant 一頁簡報](media/verifiquant_onepager.png)

## 問題

「每月存 5,000 元、年利率 2%，存 10 年有多少？」AI 馬上回答 663,598 元，卻沒有先問：錢是月初存，還是月底存？月初存的答案是 664,704 元。

金融 AI 最危險的錯通常不是算術錯。題目缺資訊、數字不合理或有歧義時，AI 會自己猜一個答案。這種錯不會當機，也不會報錯，只會安靜地進到報價和報表裡。行員只好重算，客戶也不知道答案背後的前提。

## 解法：同一題，三級保證

VerifiQuant 是放在 AI 與財務決策之間的一層驗證。要不要停下來問，由程式決定，不由模型自評。

| 層級 | AI 做什麼 | 系統怎麼驗證 | 程式碼 |
|---|---|---|---|
| **黑盒：自動測試** | 寫一段財務程式 | 依題型卡片自動產生測試：必成立的條件、換輸入重跑、換方法重算。沒通過，答案就出不去 | [`harness_demo/`](harness_demo/) |
| **白盒：決策帳本** | 寫程式，並在開頭宣告每個慣例決定（例如月初或月底） | 把每個決定翻過來重跑。答案會變、題目又沒說的決定，就停下來問人 | [`hackathon/ledger.py`](hackathon/ledger.py) |
| **認證合約** | 不寫程式，只把問題填進合約的欄位 | 合約程式事先審過。缺欄位就問，數字不合理就攔，合約庫外就拒答；換慣例只套用已驗證的改動 | [datafox-tw/icaif-verifiquant](https://github.com/datafox-tw/icaif-verifiquant) |

不管走哪一級，最後只有三種出口：**回答、澄清、拒答**，每一個都附上結構化的稽核紀錄（JSON），寫明出口、原因、證據和待決問題。審核的人看紀錄就好，不用讀程式；風控系統和 AI agent 也能直接讀。

網站有兩種模式：`?mode=pro` 給金融機構（B2B），`?mode=learn` 給一般使用者（B2C 教學模式）。

## 證據

在 80 題陷阱題上（題目缺條件、數字不合理、有歧義或超出範圍，本來就不該直接給數字），各做法仍然硬給出數字的比例：

| 做法 | 硬給數字的比例 |
|---|---|
| AI 寫程式作答，沒有檢查 | 48.8% |
| 把同一套檢查寫進提示 | 27.5% |
| VerifiQuant：用程式逐關執行 | **10.4%** |

模型為 Gemini 2.5 Flash，後兩列為三次平均。方法與數字出自 ACM ICAIF 2026 論文 *VerifiQuant: Governance-by-Execution for Financial LLM Workflows*（[DOI](https://doi.org/10.1145/3858063.3858688)）。

這組數字測的是「認證合約」這一級。黑盒與白盒是黑客松期間在這之上延伸的兩級，目前用示範案例和小型測試集驗證，沒有列在論文裡。

## 商業模式（規劃價，新臺幣）

| 階段 | 方案 | 價格 |
|---|---|---|
| 早期導入 | 付費 PoC：一個流程、30 到 50 題案例 | 3 萬元起 |
| 買家驗收 | 達標才續約 | 導入費 3 萬元（PoC 費用可抵） |
| 內部使用 | 團隊年約，含每月 1,000 件，超額每件 5 元 | 每團隊每月 1.5 萬元 |
| 全面導入 | 全行授權，不限團隊；再透過銀行與顧問平台白標給一般客戶（B2B2C，用量另計） | 每年 150 萬元起 |

以上是黑客松規劃價，不是正式報價。

## 在本機執行

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python3 run.py
```

接著打開 <http://127.0.0.1:6230/hackerthon/>。

- 黑盒與白盒的示範案例不需要網路，沙箱執行、檢查與翻轉重跑全部是真的。
- 即時模式由 Gemini 現場寫程式，需要設定 `GEMINI_API_KEY`（環境變數，或在這個資料夾放 `.env`）。
- 認證合約這一級需要完整的合約庫與引擎，本機版會改為指向線上 demo。
- 白盒引擎的測試：`python3 -m hackathon.test_ledger`（37 項）。

## 程式碼導覽

```
run.py                     本機啟動：掛上黑客松網站與黑盒主控台
hackathon/                 黑客松網站（/hackerthon/）
  __init__.py              路由、2B／2C 模式、黑盒主控台掛載
  ledger.py                白盒引擎：檢查帳本、矛盾偵測、翻轉重跑、出口判定
  ledger_cases.py          8 個白盒示範案例（每個案例展示一條規則）
  ledger_live.py           白盒即時模式：Gemini 寫程式與帳本，伺服器簽章後才會執行
  _ledger_runner.py        子行程執行器（受限 builtins、CPU 與時間上限）
  templates/ static/       頁面與前端
  test_ledger.py           白盒測試
harness_demo/              黑盒：可驗證財金程式 harness（細節見其 README）
  harness.py               十個步驟：從問題到回答、追問或拒答
  cards.py                 四張不變量卡（年金終值、房貸月付、CAGR、NPV）
  sandbox.py  _runner.py   候選程式在子行程中執行，只允許 import math
  providers.py             示範替身與 Gemini 兩種來源，介面相同
media/                     介紹影片、一頁簡報
```

## 安全設計與已知限制

- AI 寫的程式一律在子行程中執行，只允許 `import math`，並有 CPU 與時間上限。白盒即時模式只執行由本伺服器產生並簽章的程式，所以這個端點不能拿來跑任意程式碼。
- 沙箱是子行程加受限 builtins，適合示範，不是正式的安全隔離。
- 黑盒的卡片庫目前只有四種題型，題型判斷以關鍵字比對為主，換個說法可能沒命中而拒答。
- 不變量由人撰寫，寫得不夠強就可能放過錯誤程式。

## 說明

- 影片與網站中的銀行和客戶情境都是示意，不是華南銀行實際採用的系統或業務數據。
- 本 repo 的程式碼取自開發 repo [datafox-tw/VerifiQuant](https://github.com/datafox-tw/VerifiQuant/tree/a35688e)（`harness-demo` 分支，commit `a35688e`）。

## 團隊：資料星探

- 柯宥圻（台大資科碩二）
- 張騉翔（台大資科博二）
