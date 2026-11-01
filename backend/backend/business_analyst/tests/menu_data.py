"""Isolated menu/production/review/order fixtures; never production data."""
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from customers.models import Customer
from inventory.models import Ingredient, IngredientStock, MenuItemIngredient
from inventory.utils import update_menu_item_availability
from menu.models import Category, MenuItem, Platter, PlatterItem, Production, Review, Station
from orders.models import Order, OrderItem

KABUL = ZoneInfo("Asia/Kabul")


def create_menu_data(restaurant, branch, actor, other_branch, foreign_restaurant, foreign_branch):
    categories = {}
    for key, r, b, name in (("meals", restaurant, branch, "Meals"), ("drinks", restaurant, None, "Drinks"),
            ("empty", restaurant, branch, "Empty"), ("other", restaurant, other_branch, "Private category"),
            ("foreign", foreign_restaurant, foreign_branch, "Foreign category")):
        categories[key] = Category.objects.create(restaurant=r, branch=b, name=name,
            name_dari="نوشیدنی" if key == "drinks" else None, name_pashto="څښاک" if key == "drinks" else None)
    stations = {}
    for key, b, name, default, active in (("shared", None, "Main Kitchen", True, True),
            ("default", branch, "Main Kitchen", True, True), ("grill", branch, "Grill", False, True),
            ("inactive", branch, "Juice Bar", False, False)):
        stations[key] = Station.objects.create(restaurant=restaurant, branch=b, name=name,
            name_dari="کباب" if key == "grill" else None, is_default=default, is_active=active)
    stations["other"] = Station.objects.create(restaurant=restaurant, branch=other_branch, name="Private station")
    ingredients = {}
    for key, name, unit, quantity, cost, b in (("chicken", "Chicken", "kg", "10", "100", branch),
            ("rice", "Rice", "kg", "20", "20", branch), ("oil", "Oil", "l", "0", "50", branch),
            ("water", "Water", "l", "999", "0.25", None)):
        ingredients[key] = Ingredient.objects.create(restaurant=restaurant, branch=b, name=name,
            unit=unit, quantity_available=quantity, cost_per_unit=cost)
    IngredientStock.objects.create(restaurant=restaurant, branch=branch, ingredient=ingredients["water"],
        quantity_available="99", cost_per_unit="0.75")
    dishes = {}
    for key, name, price, tracked, manual, category in (("burger", "Chicken Burger", "120", False, True, "meals"),
            ("fries", "French fries", "40", False, True, "meals"), ("qabuli", "Qabuli", "150", True, True, "meals"),
            ("sold", "Daily Soup", "80", True, True, "meals"), ("no_batch", "Sambosa", "50", True, True, "meals"),
            ("hidden", "Hidden dish", "80", False, False, "meals"), ("short", "Oil dish", "70", False, True, "meals"),
            ("no_recipe", "Recipe missing", "30", False, True, "meals"), ("tea", "Tea", "20", False, True, "drinks"),
            ("uncategorized", "Uncategorized", "33", False, True, "meals")):
        dishes[key] = MenuItem.objects.create(restaurant=restaurant, branch=None if key == "tea" else branch,
            category=categories[category], name=name, price=price, uses_daily_production=tracked,
            is_manually_available=manual, station=stations["grill"] if key == "burger" else None,
            name_dari="برگر مرغ" if key == "burger" else None,
            name_pashto="د چرګ برګر" if key == "burger" else None)
    MenuItem.objects.filter(pk=dishes["uncategorized"].pk).update(category=None)
    for key, r, b, category in (("other", restaurant, other_branch, categories["other"]),
            ("foreign", foreign_restaurant, foreign_branch, categories["foreign"])):
        dishes[key] = MenuItem.objects.create(restaurant=r, branch=b, category=category,
            name="PRIVATE " + key, price="999")
    for dish, ingredient, quantity in (("burger", "chicken", "0.125"), ("burger", "rice", "0.050"),
            ("fries", "rice", "0.200"), ("qabuli", "rice", "0.300"), ("sold", "rice", "0.100"),
            ("no_batch", "rice", "0.100"), ("hidden", "rice", "0.100"), ("short", "oil", "1.000"),
            ("tea", "water", "0.100")):
        MenuItemIngredient.objects.create(menu_item=dishes[dish], ingredient=ingredients[ingredient], quantity_required=quantity)
    batches = {}
    for key, produced, remaining in (("qabuli", 20, 7), ("sold", 10, 0)):
        batches[key] = Production.objects.create(restaurant=restaurant, branch=branch, menu_item=dishes[key],
            quantity_produced=produced, quantity_remaining=remaining, notes="Synthetic current batch", created_by=actor)
    for key, dish in dishes.items():
        if key not in {"other", "foreign"}:
            update_menu_item_availability(dish, branch=branch)
            dish.refresh_from_db()
    platters = {}
    for key, name, price in (("family", "Family Platter", "300"), ("problem", "Oil Platter", "170"), ("empty", "Empty Platter", "10")):
        platters[key] = Platter.objects.create(restaurant=restaurant, branch=branch, category=categories["meals"],
            station=stations["inactive"] if key == "family" else None, name=name, price=price)
    for platter, dish, quantity in (("family", "burger", "0.500"), ("family", "fries", "1.250"), ("problem", "short", "1.000")):
        PlatterItem.objects.create(platter=platters[platter], menu_item=dishes[dish], quantity=quantity)
    customer = Customer.objects.create(phone="0701234567", address="PRIVATE_HOME_ADDRESS")
    orders = {}
    def order(key, day, status="completed", discount="0", r=restaurant, b=branch):
        row = Order.objects.create(restaurant=r, branch=b, name="PRIVATE_GUEST", phone="0709999999",
            customer=customer, order_type="takeaway", status="pending", discount_percent=discount,
            delivery_fee="999")
        Order.objects.filter(pk=row.pk).update(status=status, created_at=datetime.fromisoformat(day).replace(tzinfo=KABUL))
        row.refresh_from_db()
        orders[key] = row
        return row
    def line(o, product, quantity, price, status="ready"):
        row = OrderItem.objects.create(order=o, menu_item=product if isinstance(product, MenuItem) else None,
            platter=product if isinstance(product, Platter) else None, quantity=quantity, price_at_order=price or "40", status=status)
        if price is None:
            OrderItem.objects.filter(pk=row.pk).update(price_at_order=None)
        return row
    a = order("oct_start", "2026-10-01T00:00:00", discount="10")
    line(a, dishes["burger"], 2, "100")
    line(a, platters["family"], 1, "250")
    line(a, dishes["burger"], 3, "100", "cancelled")
    b = order("oct_end", "2026-10-31T23:59:59", status="delivered")
    line(b, dishes["burger"], 1, "110")
    line(b, dishes["fries"], 2, None)
    s = order("sep", "2026-09-15T12:00:00")
    line(s, dishes["burger"], 1, "90")
    line(s, dishes["tea"], 2, "10")
    line(order("nov", "2026-11-01T00:00:00"), dishes["burger"], 1, "130")
    line(order("pending", "2026-10-15T12:00:00", "pending"), dishes["burger"], 50, "120")
    line(order("cancelled", "2026-10-15T12:00:00", "cancelled"), dishes["burger"], 50, "120")
    line(order("other", "2026-10-15T12:00:00", r=restaurant, b=other_branch), dishes["other"], 999, "999")
    line(order("foreign", "2026-10-15T12:00:00", r=foreign_restaurant, b=foreign_branch), dishes["foreign"], 999, "999")
    reviews = []
    for rating, target, response, moment in ((5, "both", "Thanks", "2026-10-01T00:00:00"),
            (1, "dish", None, "2026-10-31T23:59:59"), (4, "general", "", "2026-10-15T12:00:00"),
            (2, "order", "We replied", "2026-10-15T12:00:00")):
        row = Review.objects.create(restaurant=restaurant, branch=branch, customer=customer, rating=rating,
            menu_item=dishes["burger"] if target in {"dish", "both"} else None,
            delivery=a if target in {"order", "both"} else None,
            comment={5: "Burger tasted fresh.", 1: "Burger arrived cold.", 4: "Friendly service.", 2: "Delivery was late."}[rating], response=response)
        Review.objects.filter(pk=row.pk).update(created_at=datetime.fromisoformat(moment).replace(tzinfo=KABUL))
        reviews.append(row)
    return dict(categories=categories, stations=stations, ingredients=ingredients, dishes=dishes,
        platters=platters, batches=batches, orders=orders, customer=customer, reviews=reviews)
