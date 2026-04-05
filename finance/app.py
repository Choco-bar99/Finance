import os

from cs50 import SQL
from flask import Flask, flash, redirect, render_template, request, session
from flask_session import Session
from werkzeug.security import check_password_hash, generate_password_hash
from sqlite3 import IntegrityError
from datetime import datetime

from helpers import apology, login_required, lookup, usd

# Configure application
app = Flask(__name__)

# Custom filter
app.jinja_env.filters["usd"] = usd

# Configure session to use filesystem (instead of signed cookies)
app.config["SESSION_PERMANENT"] = False
app.config["SESSION_TYPE"] = "filesystem"
Session(app)

# Configure CS50 Library to use SQLite database
db = SQL("sqlite:///finance.db")

@app.after_request
def after_request(response):
    """Ensure responses aren't cached"""
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response.headers["Expires"] = 0
    response.headers["Pragma"] = "no-cache"
    return response

@app.route("/")
@login_required
def index():
    """Show portfolio of stocks"""
    user_id = session["user_id"]

    transactions_db = db.execute(
        "SELECT symbol, SUM(shares) AS shares FROM transactions WHERE user_id = ? GROUP BY symbol HAVING SUM(shares) > 0",
        user_id) # 這裡直接用 user_id 即可

    # 1. 新增一個變數來存所有股票的總市值
    total_stock_value = 0

    for transaction in transactions_db:
        stock = lookup(transaction["symbol"])
        if stock:
            transaction["price"] = stock["price"]
            transaction["total"] = stock["price"] * transaction["shares"]
            # 2. 累加每一筆股票的總額
            total_stock_value += transaction["total"]

            # 3. 計算成本基礎和P&L
            # 獲取該股票的所有購買交易來計算平均成本
            buy_transactions = db.execute(
                "SELECT shares, price FROM transactions WHERE user_id = ? AND symbol = ? AND shares > 0",
                user_id, transaction["symbol"]
            )

            total_cost = 0
            total_shares_bought = 0

            for buy_tx in buy_transactions:
                total_cost += buy_tx["shares"] * buy_tx["price"]
                total_shares_bought += buy_tx["shares"]

            if total_shares_bought > 0:
                avg_cost = total_cost / total_shares_bought
                transaction["cost_basis"] = avg_cost
                transaction["total_cost"] = avg_cost * transaction["shares"]  # 當前持有股數的成本
                transaction["pnl"] = transaction["total"] - transaction["total_cost"]
                transaction["pnl_percent"] = ((transaction["price"] - avg_cost) / avg_cost) * 100 if avg_cost > 0 else 0
            else:
                transaction["cost_basis"] = 0
                transaction["total_cost"] = 0
                transaction["pnl"] = 0
                transaction["pnl_percent"] = 0

    cash_db = db.execute("SELECT cash FROM users WHERE id = ?", user_id)
    cash = cash_db[0]["cash"]

    # 3. 計算 股票總市值 + 現金
    grand_total = cash + total_stock_value

    # 5. 計算總體P&L
    total_pnl = 0
    total_cost_basis = 0
    for transaction in transactions_db:
        if "pnl" in transaction:
            total_pnl += transaction["pnl"]
        if "total_cost" in transaction:
            total_cost_basis += transaction["total_cost"]

    total_pnl_percent = (total_pnl / total_cost_basis * 100) if total_cost_basis > 0 else 0

    # 4. 把 grand_total 傳給 index.html
    return render_template("index.html", database=transactions_db, cash=cash, total=grand_total, total_pnl=total_pnl, total_pnl_percent=total_pnl_percent, usd=usd)



@app.route("/buy", methods=["GET", "POST"])
@login_required
def buy():
    if request.method == "POST":
        symbol = request.form.get("symbol").upper()
        shares = request.form.get("shares")

        # 檢查 symbol 是否有效
        stock = lookup(symbol)
        print(f"Lookup result: {stock}")  # 🛠️ Debug

        if stock is None:
            return apology("Invalid stock symbol")

        # 檢查 shares 是否為有效整數
        try:
            shares = int(shares)
            if shares <= 0:
                return apology("Must buy at least 1 share")
        except ValueError:
            return apology("Invalid number of shares")

        # 計算價格
        price_per_share = stock["price"]
        total_price = price_per_share * shares
        print(f"Buying {shares} shares of {symbol} at {price_per_share} each, total cost: {total_price}")  # 🛠️ Debug

        # 檢查使用者現金餘額
        user_id = session["user_id"]
        user_cash = db.execute("SELECT cash FROM users WHERE id = ?", user_id)[0]["cash"]
        print(f"User cash before purchase: {user_cash}")  # 🛠️ Debug

        if total_price > user_cash:
            return apology("Not enough cash")

        # 開始交易（確保原子性）
        try:
            db.execute("BEGIN TRANSACTION")

            # 更新使用者現金
            db.execute("UPDATE users SET cash = cash - ? WHERE id = ?", total_price, user_id)

            # 記錄交易
            db.execute(
                "INSERT INTO transactions (user_id, symbol, shares, price) VALUES (?, ?, ?, ?)",
                user_id, symbol, shares, price_per_share
            )

            db.execute("COMMIT")
            print("Transaction successful!")  # 🛠️ Debug
        except Exception as e:
            db.execute("ROLLBACK")
            print(f"Transaction failed: {e}")  # 🛠️ Debug
            return apology("Transaction error")

        return redirect("/")  # 可能的問題點
    return render_template("buy.html")


@app.route("/sell", methods=["GET", "POST"])
@login_required
def sell():
    """Sell shares of stock"""
    user_id = session["user_id"]

    if request.method == "GET":
        # 查詢目前持有的股票清單
        rows = db.execute(
            "SELECT symbol FROM transactions WHERE user_id = ? GROUP BY symbol HAVING SUM(shares) > 0",
            user_id
        )
        return render_template("sell.html", symbols=[row["symbol"] for row in rows])

    else:
        symbol = request.form.get("symbol")
        shares_input = request.form.get("shares")

        # 1. 驗證輸入
        if not symbol:
            return apology("must provide symbol")
        
        try:
            shares_to_sell = int(shares_input)
            if shares_to_sell <= 0:
                return apology("shares must be a positive integer")
        except (ValueError, TypeError):
            return apology("invalid shares")

        # 2. 檢查使用者持股數量
        # 注意：這裡使用 rows[0]["total"] 來抓取 SUM 的結果
        rows = db.execute(
            "SELECT SUM(shares) AS total FROM transactions WHERE user_id = ? AND symbol = ?",
            user_id, symbol
        )
        
        user_shares_real = rows[0]["total"] if rows[0]["total"] else 0

        if shares_to_sell > user_shares_real:
            return apology("too many shares")

        # 3. 獲取最新市價
        stock = lookup(symbol)
        if not stock:
            return apology("invalid symbol")

        transaction_value = shares_to_sell * stock["price"]

        # 4. 更新資料庫
        # 更新使用者現金
        db.execute("UPDATE users SET cash = cash + ? WHERE id = ?", transaction_value, user_id)
        
        # 插入交易紀錄 (關鍵修正：將 date 改為 timestamp)
        db.execute(
            "INSERT INTO transactions (user_id, symbol, shares, price, timestamp) VALUES (?, ?, ?, ?, ?)",
            user_id, stock["symbol"], -shares_to_sell, stock["price"], datetime.now()
        )

        flash(f"Sold {shares_to_sell} shares of {stock['symbol']}!")
        return redirect("/")


@app.route("/register", methods=["GET", "POST"])
def register():
    """Register user"""
    if request.method == "GET":
        return render_template("register.html")

    else:
        username = request.form.get("username")
        password = request.form.get("password")
        confirmation = request.form.get("confirmation")

        if not username:
            return apology("You should give username", 400)
        if not password:
            return apology("You should give password", 400)
        if not confirmation:
            return apology("You should give confirmation", 400)
        if password != confirmation:
            return apology("Your password do not match", 400)

        hash = generate_password_hash(password)

        existing_user = db.execute("SELECT * FROM users WHERE username = ?", username)
        if existing_user:
            return apology("Username already exists", 400)

        new_user = db.execute(
            "INSERT INTO users (username, hash) VALUES (?, ?)", username, hash)
        if not new_user:
            return apology("Registration failed", 400)

        session["user_id"] = new_user
        return redirect("/")



@app.route("/login", methods=["GET", "POST"])
def login():
    """Log user in"""
    session.clear()
    if request.method == "POST":
        username = request.form.get("username")
        password = request.form.get("password")
        if not username or not password:
            return apology("Must provide username and password", 403)
        rows = db.execute("SELECT * FROM users WHERE username = ?", username)
        if len(rows) != 1 or not check_password_hash(rows[0]["hash"], password):
            return apology("Invalid username and/or password", 403)
        session["user_id"] = rows[0]["id"]
        return redirect("/")
    return render_template("login.html")

@app.route("/logout")
def logout():
    """Log user out"""
    session.clear()
    return redirect("/")

@app.route("/quote", methods=["GET", "POST"])
@login_required
def quote():
    """Get stock quote."""
    if request.method == "POST":
        symbol = request.form.get("symbol")

        if not symbol:
            return apology("Must provide symbol")

        stock = lookup(symbol.upper())
        print(stock)

        if stock is None:
            return apology("Invalid symbol")

        return render_template("quoted.html", stock=stock)

    return render_template("quote.html")

@app.route("/history")
@login_required
def history():
    """Show history of transactions"""
    user_id = session["user_id"]

    # 分頁參數
    page = request.args.get('page', 1, type=int)
    per_page = 10  # 每頁顯示10筆交易
    offset = (page - 1) * per_page

    # 獲取總交易數量
    total_transactions = db.execute(
        "SELECT COUNT(*) as count FROM transactions WHERE user_id = ?",
        user_id
    )[0]['count']

    # 計算總頁數
    total_pages = (total_transactions + per_page - 1) // per_page

    # 計算頁碼區間
    page_start = 1 if page <= 3 else page - 2
    page_end = total_pages if page + 2 > total_pages else page + 2
    pages = list(range(page_start, page_end + 1))

    # 查詢該使用者的交易紀錄，按時間倒序排列，分頁
    transactions = db.execute(
        "SELECT symbol, shares, price, timestamp FROM transactions WHERE user_id = ? ORDER BY timestamp DESC LIMIT ? OFFSET ?",
        user_id, per_page, offset
    )

    return render_template("history.html",
                         transactions=transactions,
                         page=page,
                         total_pages=total_pages,
                         total_transactions=total_transactions,
                         pages=pages)


def usd(value):
    """Format value as USD."""
    return f"${value:,.2f}"
