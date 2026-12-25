import json, sqlite3, time, secrets, hashlib, math, os, re, asyncio
from contextvars import ContextVar
from contextlib import contextmanager
from typing import Literal
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse, JSONResponse
from pydantic import BaseModel, Field, ConfigDict
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings


def load(name):
    with open("twiggy_genie_v1/" + name + ".json") as f:
        return {x["id"]: x for x in json.load(f)}


R, D = load("restaurants"), load("dishes")
for r in R.values():
    del r["description"]
cities = sorted({r["city"] for r in R.values()})


def center(city):
    rows = [r for r in R.values() if r["city"] == city]
    return [sum(r[k] for r in rows) / len(rows) for k in ("lat", "lng")]


class Profile(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    city: str = "Bengaluru"
    address: str = "City centre"
    lat: float | None = Field(None, ge=-90, le=90)
    lng: float | None = Field(None, ge=-180, le=180)
    diet: Literal["veg", "jain", "eggetarian", "nonveg"] = "veg"
    allergens: list[str] = []
    budget: int = Field(500, gt=0)


class Login(BaseModel):
    email: str = Field(pattern=r"^\S+@\S+\.\S+$", max_length=200)
    password: str = Field(min_length=8, max_length=128)


class Signup(Login):
    profile: Profile


def normalize(a):
    a = a.lower().strip().replace(" ", "_").replace("-", "_").removesuffix("s")
    return {
        "milk": "dairy",
        "groundnut": "peanut",
        "ground_nut": "peanut",
        "treenut": "tree_nut",
        "tree_nut": "tree_nut",
        "soya": "soy",
        "wheat": "gluten",
        "prawn": "shellfish",
    }.get(a, a)


def profile(p):
    v = p.model_dump()
    v["city"] = next(
        (
            c
            for c in cities
            if c.lower() == p.city.lower().replace("bangalore", "bengaluru")
        ),
        None,
    )
    if not v["city"] or (p.lat is None) != (p.lng is None):
        raise HTTPException(422, "Check city and coordinates")
    if p.lat is None:
        v["lat"], v["lng"] = center(v["city"])
    a = {normalize(x) for x in p.allergens}
    if "nut" in a:
        a.remove("nut")
        a.update(["peanut", "tree_nut"])
    if a - {"peanut", "tree_nut", "egg", "gluten", "soy", "shellfish", "dairy"}:
        raise HTTPException(422, "Allergen missing from catalogue labels")
    v["allergens"] = sorted(a)
    return v


db = os.getenv("DB", "twiggy.db")
with sqlite3.connect(db) as c:
    c.executescript("""
    create table if not exists users(id integer primary key,email text unique,salt blob,pw blob,state text);
    create table if not exists sessions(hash text primary key,uid integer,expires real);
    """)
auth = ContextVar("token", default="")


def digest(t):
    return hashlib.sha256(t.encode()).hexdigest()


@contextmanager
def state():
    with sqlite3.connect(db, timeout=10) as c:
        c.execute("begin immediate")
        row = c.execute(
            "select users.id,state from users join sessions on uid=users.id where hash=? and expires>?",
            (digest(auth.get()), time.time()),
        ).fetchone()
        if not row:
            raise HTTPException(401, "Log in again")
        s = json.loads(row[1])
        yield s
        c.execute("update users set state=? where id=?", (json.dumps(s), row[0]))


security = TransportSecuritySettings(
    allowed_hosts=os.getenv("HOSTS", "localhost:*,127.0.0.1:*,testserver").split(","),
    allowed_origins=os.getenv("ORIGINS", "http://localhost:*,http://127.0.0.1:*").split(
        ","
    ),
)
m = FastMCP(
    "Twiggy", stateless_http=True, json_response=True, transport_security=security
)
remote = m.streamable_http_app()
app = FastAPI(lifespan=remote.router.lifespan_context)


@app.middleware("http")
async def guard(req: Request, call_next):
    token = req.headers.get("authorization", "")
    auth.set(token[7:] if token.lower().startswith("bearer ") else "")
    if req.url.path.startswith("/mcp"):
        try:
            with state():
                pass
        except HTTPException:
            return JSONResponse(
                {"error": "Unauthorized"}, 401, headers={"WWW-Authenticate": "Bearer"}
            )
    return await call_next(req)


def issue(p=None, login=None):
    t = secrets.token_urlsafe(32)
    email = login.email.lower() if login else None
    with sqlite3.connect(db) as c:
        if p:
            salt = os.urandom(16)
            pw = (
                hashlib.scrypt(login.password.encode(), salt=salt, n=16384, r=8, p=1)
                if login
                else None
            )
            try:
                uid = c.execute(
                    "insert into users(email,salt,pw,state) values (?,?,?,?)",
                    (
                        email,
                        salt,
                        pw,
                        json.dumps(
                            dict(profile=profile(p), cart={}, orders=[], preview=None)
                        ),
                    ),
                ).lastrowid
            except sqlite3.IntegrityError:
                raise HTTPException(409, "Email already registered")
        else:
            row = c.execute(
                "select id,salt,pw from users where email=?", (email,)
            ).fetchone()
            if not row or not secrets.compare_digest(
                row[2],
                hashlib.scrypt(login.password.encode(), salt=row[1], n=16384, r=8, p=1),
            ):
                raise HTTPException(401, "Invalid login")
            uid = row[0]
        c.execute(
            "insert into sessions values(?,?,?)", (digest(t), uid, time.time() + 86400)
        )
    return {"token": t}


@app.post("/api/eval/token")
def token(p: Profile):
    return issue(p)


@app.post("/api/signup")
def signup(a: Signup):
    return issue(a.profile, a)


@app.post("/api/login")
def login(a: Login):
    return issue(login=a)


@app.get("/api/profile")
def me():
    with state() as s:
        return s["profile"]


@app.put("/api/profile")
def edit(p: Profile):
    with state() as s:
        s.update(profile=profile(p), cart={}, preview=None)
        s.pop("pending", None)
        s.pop("filters", None)
        return s["profile"]


def eta(d, p):
    r = R[d["restaurant_id"]]
    a, b = map(math.radians, [p["lat"], r["lat"]])
    h = (
        math.sin((a - b) / 2) ** 2
        + math.cos(a)
        * math.cos(b)
        * math.sin(math.radians(r["lng"] - p["lng"]) / 2) ** 2
    )
    return d["prep_minutes"] + math.ceil(12742 * math.asin(min(1, math.sqrt(h))) * 3)


def eligible(d, p):
    r = R[d["restaurant_id"]]
    diet = p["diet"]
    return (
        r["is_open"]
        and r["city"] == p["city"]
        and (
            diet == "nonveg"
            or d["veg_type"] == "veg"
            or diet == "eggetarian"
            and d["veg_type"] == "egg"
        )
        and (diet != "jain" or d["jain_friendly"])
        and not set(p["allergens"]).intersection(d["allergens"])
    )


class Restaurant(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    lat: float
    lng: float
    rating: float
    open_hours: str
    is_open: bool
    price_band: int


class Dish(BaseModel):
    id: str
    restaurant_id: str
    name: str
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    price: int
    prep_minutes: int
    rating: float
    eta_minutes: int | None = None
    eligible: bool | None = None
    quantity: int | None = None

    def __getitem__(self, key):
        return getattr(self, key)


class Result(BaseModel):
    ok: bool = True
    message: str = ""
    restaurants: list[Restaurant] = []
    dishes: list[Dish] = []
    items: list[Dish] = []
    total: int = 0
    eta_minutes: int = 0
    confirmation_id: str | None = None
    expires_at: float | None = None
    requires_extra_confirmation: bool = False
    order_id: str | None = None
    status: str | None = None
    address: str | None = None


def fail(msg):
    return Result(ok=False, message=msg)


@m.tool()
def search_restaurants(
    query: str = "",
    cuisine: str = "",
    veg: bool = False,
    max_price: int | None = None,
    min_rating: float = 0,
    max_eta: int | None = None,
    min_spice: int = 1,
    max_spice: int = 5,
    jain: bool = False,
    exclude_allergens: list[str] | None = None,
) -> Result:
    """Open restaurants and matching dishes in your city. Rating filters restaurants, ETA in minutes, price per dish in INR. Profile always enforced."""
    with state() as s:
        p = s["profile"]
        excluded = set()
        for allergen in exclude_allergens or []:
            normalized = normalize(allergen)
            excluded.update(["peanut", "tree_nut"] if normalized == "nut" else [normalized])
        rows = []
        for d in D.values():
            r = R[d["restaurant_id"]]
            if (
                not eligible(d, p)
                or cuisine.lower() not in r["cuisine"].lower()
                or r["rating"] < min_rating
            ):
                continue
            if (
                query.lower()
                not in " ".join([d["name"], r["name"], r["cuisine"]]).lower()
            ):
                continue
            if (
                (veg or jain)
                and d["veg_type"] != "veg"
                or jain
                and not d["jain_friendly"]
            ):
                continue
            if not min_spice <= d["spice_level"] <= max_spice or set(
                excluded
            ).intersection(d["allergens"]):
                continue
            minutes = eta(d, p)
            if (
                max_eta is not None
                and minutes > max_eta
                or d["price"] > (p["budget"] if max_price is None else max_price)
            ):
                continue
            rows.append(dict(d, eta_minutes=minutes))
        rows.sort(key=lambda x: (-x["rating"], x["price"]))
        return Result(
            restaurants=[R[k] for k in dict.fromkeys(x["restaurant_id"] for x in rows)],
            dishes=rows[:50],
        )


@m.tool()
def get_menu(restaurant_id: str) -> Result:
    """Menu with profile eligibility and ETA. Only eligible items may be added."""
    with state() as s:
        p = s["profile"]
        if restaurant_id not in R:
            return fail("Unknown restaurant")
        return Result(
            restaurants=[R[restaurant_id]],
            dishes=[
                dict(d, eligible=eligible(d, p), eta_minutes=eta(d, p))
                for d in D.values()
                if d["restaurant_id"] == restaurant_id
            ],
        )


def cart(s):
    items = [dict(D[k], quantity=q) for k, q in s["cart"].items()]
    return Result(
        items=items,
        total=sum(x["price"] * x["quantity"] for x in items),
        eta_minutes=max((eta(x, s["profile"]) for x in items), default=0),
        address=s["profile"]["address"],
    )


@m.tool()
def view_cart() -> Result:
    """Current cart in INR."""
    with state() as s:
        return cart(s)


@m.tool()
def add_to_cart(
    dish_id: str,
    quantity: int = 1,
    mode: Literal["add", "set"] = "add",
    replace_id: str | None = None,
    restaurant_id: str | None = None,
) -> Result:
    """Add units or set absolute quantity (set zero removes). Optional atomic swap via replace_id."""
    with state() as s:
        d = D.get(dish_id)
        if not d or restaurant_id and restaurant_id != d["restaurant_id"]:
            return fail("Invalid dish")
        if not eligible(d, s["profile"]):
            return fail("Blocked by diet, allergy, city or closed restaurant")
        if quantity < 0 or quantity == 0 and mode == "add":
            return fail("Invalid quantity")
        c = s["cart"].copy()
        if replace_id:
            if replace_id not in c or quantity == 0:
                return fail("Invalid replacement")
            del c[replace_id]
        n = quantity + (c.get(dish_id, 0) if mode == "add" else 0)
        if n > 100 or any(D[k]["restaurant_id"] != d["restaurant_id"] for k in c):
            return fail("Use one restaurant and at most 100 per item")
        if n:
            c[dish_id] = n
        else:
            c.pop(dish_id, None)
        if cart(dict(s, cart=c)).total > s["profile"]["budget"]:
            return fail("Over budget. Change your profile budget first.")
        s.update(cart=c, preview=None)
        return cart(s)


@m.tool()
def preview_order() -> Result:
    """Review cart before asking for consent. ID expires after five minutes."""
    with state() as s:
        if not s["cart"]:
            return fail("Empty cart")
        if not all(eligible(D[k], s["profile"]) for k in s["cart"]):
            return fail("Unavailable")
        out = cart(s)
        out.confirmation_id = secrets.token_urlsafe(20)
        out.expires_at = time.time() + 300
        out.requires_extra_confirmation = out.total > 2000
        s["preview"] = out.model_dump()
        return out


def current(o):
    out = Result(**o["details"])
    if out.status != "CANCELLED":
        out.status = [
            "PLACED",
            "ACCEPTED",
            "PREPARING",
            "OUT_FOR_DELIVERY",
            "DELIVERED",
        ][min(4, max(0, int((time.time() - o["start"]) / 15)))]
    return out


@m.tool()
def place_order(confirmation_id: str, confirm_high_value: bool = False) -> Result:
    """Only after explicit consent. Above INR 2000 ask again and pass confirm_high_value on the second call."""
    with state() as s:
        v = s["preview"]
        if (
            not v
            or not confirmation_id
            or v["confirmation_id"] != confirmation_id
            or v["expires_at"] <= time.time()
        ):
            return fail("Preview expired or invalid")
        out = cart(s)
        if (
            out.model_dump()["items"] != v["items"]
            or out.total > s["profile"]["budget"]
            or not all(eligible(D[k], s["profile"]) for k in s["cart"])
        ):
            return fail("Order unavailable")
        if out.total > 2000 and not (v.get("asked") and confirm_high_value):
            v["asked"] = True
            return Result(
                ok=False,
                requires_extra_confirmation=True,
                message=f"Total ₹{out.total} exceeds ₹2,000. Confirm again with yes?",
            )
        out.order_id = secrets.token_hex(10)
        out.status = "PLACED"
        s["orders"].append(dict(start=time.time(), details=out.model_dump()))
        s.update(cart={}, preview=None)
        return out


def order(s, key):
    return next(
        (
            o
            for o in reversed(s["orders"])
            if not key or o["details"]["order_id"] == key
        ),
        None,
    )


@m.tool()
def track_order(order_id: str = "") -> Result:
    """Track your order, latest by default."""
    with state() as s:
        o = order(s, order_id)
        return current(o) if o else fail("No such order")


@m.tool()
def cancel_order(order_id: str) -> Result:
    """Cancel before preparation starts."""
    with state() as s:
        o = order(s, order_id)
        if not o or current(o).status not in ["PLACED", "ACCEPTED"]:
            return fail("Cannot cancel")
        o["details"]["status"] = "CANCELLED"
        return current(o)


async def invoke(name, args):
    result = await m.call_tool(name, args)
    return Result.model_validate(result[1])


@app.post("/api/tools/{name}")
async def commerce(name: str, args: dict):
    with state():
        pass
    try:
        return await invoke(name, args)
    except Exception as e:
        raise HTTPException(422, "Invalid tool or parameters") from e


class Chat(BaseModel):
    text: str = Field(min_length=1, max_length=500)


def describe(result):
    return (
        ", ".join(f"{x['quantity']} × {x['name']}" for x in result.items)
        + f" · ₹{result.total} · {result.eta_minutes} min"
    )


def parse(t):
    num = re.search(
        r"\b(\d+|two|three|do|teen)\s+(?!minutes|min\b|that\b|rupees)", t + " "
    )
    qty = 1
    if (
        num
        and not re.search(
            r"(under|below|within|₹|budget|in|from)\s*$", t[: num.start()]
        )
        and not re.search(r"\bfrom .+\d+", t)
    ):
        qty = {"two": 2, "three": 3, "do": 2, "teen": 3}.get(
            num[1], int(num[1]) if num[1].isdigit() else 1
        )
    if "for two" in t:
        qty = 2
    if re.match(r"(make it|change quantity)", t):
        amount = re.search(r"\d+", t)
        if amount:
            qty = int(amount[0])
    price = re.search(r"(under|below|within|budget|max)\s*₹?\s*(\d+)", t)
    minutes = re.search(r"(\d+)\s*min", t)
    filters = dict(
        veg=bool(re.search(r"\bveg(etarian)?\b", t)) and "non-veg" not in t,
        jain="jain" in t,
        min_spice=(
            4
            if re.search(r"spicy|teekha|teekhi", t)
            and not re.search("less spicy|not spicy", t)
            else 1
        ),
        max_spice=2 if re.search("mild|less spicy|not spicy", t) else 5,
        exclude_allergens=[],
    )
    if minutes:
        filters["max_eta"] = int(minutes[1])
    for a in [
        "peanut",
        "groundnut",
        "tree nut",
        "milk",
        "dairy",
        "gluten",
        "soy",
        "egg",
        "shellfish",
        "nut",
    ]:
        if re.search(
            r"(?:no|without|allergic to|avoid|exclude)\b.{0,30}\b"
            + a
            + r"s?\b|\b"
            + a
            + r"[- ]free",
            t,
        ):
            filters["exclude_allergens"] += (
                ["tree_nut", "peanut"] if a == "nut" else [normalize(a)]
            )
    restaurant = re.search(r"from ([\w &]+?\d+)\b", t)
    cuisine = next(
        (
            c
            for c in [
                "north indian",
                "south indian",
                "dessert",
                "chinese",
                "seafood",
                "healthy",
                "street food",
            ]
            if c in t
        ),
        "",
    )
    names = {d["name"].lower().split(" (")[0] for d in D.values()}
    dish = next((n for n in sorted(names, key=lambda s: (-len(s), s)) if n in t), "")
    if not dish:
        dish = next(
            (
                n
                for n in [
                    "chicken biryani",
                    "paneer biryani",
                    "prawn curry",
                    "egg fried rice",
                    "fried rice",
                    "biryani",
                    "paneer",
                    "chicken",
                    "dosa",
                    "pizza",
                    "pasta",
                    "burger",
                    "rice",
                    "salad",
                    "dal",
                    "roti",
                    "cake",
                    "idli",
                    "prawn",
                    "mutton",
                    "samosa",
                ]
                if re.search(r"\b" + n + r"s?\b", t)
            ),
            "",
        )
    filters.update(query=restaurant[1] if restaurant else dish, cuisine=cuisine)
    return (
        filters,
        qty,
        int(price[2]) if price else None,
    )


async def respond(t, call):
    t = t.lower().strip(" .!?")
    with state() as s:
        p = s["profile"]
        pending = s.pop("pending", None)
        previous = s.get("filters", {})
        usual = next(
            (
                o["details"]["items"]
                for o in reversed(s["orders"])
                if current(o).status != "CANCELLED"
            ),
            [],
        )
    if t in ["yes", "haan", "han", "confirm"]:
        if not pending:
            return "Please ask for a cart preview first."
        out = await call("place_order", **pending)
        if out.requires_extra_confirmation:
            with state() as s:
                s["pending"] = dict(pending, confirm_high_value=True)
        return "Order placed · " + out.order_id if out.ok else out.message
    if t in ["no", "nope", "nahi"]:
        with state() as s:
            s["preview"] = None
        return "Order paused. Your cart is still here."
    if re.search(r"\b(track|status|cancel)\b", t):
        out = await call("track_order")
        if out.ok and "cancel" in t:
            out = await call("cancel_order", order_id=out.order_id)
        return out.status or out.message
    c = await call("view_cart")
    if t in ["clear", "clear cart", "empty cart"]:
        for x in c.items:
            await call("add_to_cart", dish_id=x["id"], mode="set", quantity=0)
        return "Cart cleared."
    f, q, limit = parse(t)
    last = c.items[-1] if c.items else None
    args = None
    if t in ["cart", "preview", "checkout", "view cart", "preview order"]:
        if not last:
            return "Your cart is empty. What would you like?"
    elif re.match(r"(make it|change quantity|double it)", t):
        if not last or not re.search(r"two|three|\d|double", t):
            return "Which dish and quantity would you like?"
        args = dict(
            dish_id=last["id"],
            quantity=last["quantity"] * 2 if "double" in t else q,
            mode="set",
        )
        limit = previous.get("limit")
        f = previous.get("f", f)
    elif "usual" in t:
        if len(usual) != 1:
            return "Which dish would you like to repeat?"
        args = dict(dish_id=usual[0]["id"], quantity=usual[0]["quantity"])
    else:
        swap = bool(re.search(r"swap|replace|less spicy", t))
        target = last
        if swap:
            matches = [
                x
                for x in c.items
                if any(w in t.split() for w in x["name"].lower().split())
            ]
            if len(matches) == 1:
                target = matches[0]
            elif len(c.items) != 1:
                return "Which cart item should I replace?"
            q = target["quantity"]
            limit = previous.get("limit") if limit is None else limit
            old = previous.get("f", {})
            f["exclude_allergens"] += old.get("exclude_allergens", [])
            for k in ["veg", "jain"]:
                f[k] |= old.get(k, False)
            if "max_eta" in old:
                f.setdefault("max_eta", old["max_eta"])
            if "less spicy" in t:
                f.update(query="", max_spice=target["spice_level"] - 1)
            elif " for " in t:
                f["query"] = parse(t.split(" for ")[-1])[0]["query"]
        elif not (
            f["query"]
            or f["cuisine"]
            or limit
            or re.search("veg|jain|spicy|mild|lunch|dinner|breakfast|teekh", t)
        ):
            return "What dish or cuisine would you like?"
        available = (
            min(p["budget"], limit if limit is not None else p["budget"]) - c.total
        )
        if swap:
            available += target["quantity"] * target["price"]
        if q < 1:
            return "How many servings would you like?"
        f["max_price"] = available // q
        results = await call("search_restaurants", **f)
        options = [
            d
            for d in results.dishes
            if not last
            or swap
            and len(c.items) == 1
            or d["restaurant_id"] == last["restaurant_id"]
        ]
        if not options:
            return f"No safe match for {q} serving(s) within ₹{available} and your filters. Try another dish?"
        d = options[0]
        args = dict(dish_id=d["id"], quantity=q)
        if swap:
            args["replace_id"] = target["id"]
    if args:
        if (
            limit is not None
            and args.get("mode") == "set"
            and c.total + (args["quantity"] - last["quantity"]) * last["price"] > limit
        ):
            return "That exceeds your requested budget."
        out = await call("add_to_cart", **args)
        if not out.ok:
            return out.message
        with state() as s:
            s["filters"] = dict(f=f, limit=limit)
    out = await call("preview_order")
    if not out.ok:
        return out.message
    with state() as s:
        s["pending"] = dict(confirmation_id=out.confirmation_id)
    return (
        R[out.items[0]["restaurant_id"]]["name"]
        + " · "
        + describe(out)
        + " · "
        + out.address
        + ". Place this order? Reply yes."
    )


def event(data):
    return "data: " + json.dumps(data) + "\n\n"


@app.post("/api/chat")
async def chat(msg: Chat):
    with state():
        pass

    async def stream():
        queue = asyncio.Queue()

        async def call(name, **kwargs):
            out = await invoke(name, kwargs)
            await queue.put(
                dict(tool=name, ok=out.ok, count=len(out.dishes), total=out.total)
            )
            return out

        async def run():
            try:
                answer = await respond(msg.text, call)
                for word in answer.split(" "):
                    await queue.put(dict(text=word + " "))
                    await asyncio.sleep(0.008)
            finally:
                await queue.put(None)

        task = asyncio.create_task(run())
        while (item := await queue.get()) is not None:
            yield event(item)
        await task

    return StreamingResponse(
        stream(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
    )


@app.get("/api/events")
async def events():
    with state():
        pass

    async def stream():
        prev = None
        while True:
            with state() as s:
                o = order(s, "")
                item = dict(
                    cart=cart(s).model_dump(),
                    order=current(o).model_dump() if o else None,
                )
            if item != prev:
                yield event(item)
            prev = item
            await asyncio.sleep(2)

    return StreamingResponse(
        stream(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
    )


@app.get("/")
def home():
    return FileResponse("index.html")


app.mount("/", remote)
