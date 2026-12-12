import os
import random
from datetime import date, datetime, timedelta
from sqlalchemy import create_engine, text

DEMO_ADMIN_URL = os.environ["DEMO_ADMIN_URL"]

FIRST_NAMES = [
    "Aarav", "Vivaan", "Aditya", "Vihaan", "Arjun", "Sai", "Reyansh", "Ayaan", "Krishna", "Ishaan",
    "Ananya", "Diya", "Saanvi", "Aadhya", "Kiara", "Myra", "Pari", "Navya", "Riya", "Kavya",
    "Rohan", "Vikram", "Siddharth", "Neha", "Priya", "Pooja", "Rahul", "Amit", "Sneha", "Karan",
]

LAST_NAMES = [
    "Sharma", "Verma", "Patel", "Reddy", "Nair", "Iyer", "Gupta", "Mehta", "Joshi", "Kulkarni",
    "Deshmukh", "Singh", "Kumar", "Chopra", "Malhotra", "Bose", "Banerjee", "Chatterjee", "Rao", "Das",
]

INDIAN_CITIES = [
    "Mumbai", "Delhi", "Bengaluru", "Hyderabad", "Ahmedabad", "Chennai", "Kolkata",
    "Pune", "Jaipur", "Lucknow", "Kanpur", "Nagpur", "Indore", "Bhopal", "Surat",
]

CATEGORIES = [
    "Electronics", "Fashion", "Home & Kitchen", "Books", "Sports & Fitness", "Groceries",
]

PRODUCT_ADJECTIVES = ["Pro", "Max", "Ultra", "Lite", "Plus", "Classic", "Smart", "Eco"]
PRODUCT_NOUNS = [
    "Headphones", "Watch", "Backpack", "Bottle", "Lamp", "Keyboard", "Mouse", "Shoes",
    "Jacket", "Notebook", "Blender", "Kettle", "Mat", "Speaker", "Charger",
]

ORDER_STATUSES = ["COMPLETED", "COMPLETED", "COMPLETED", "PENDING", "SHIPPED", "CANCELLED"]


def seed_database() -> None:
    random.seed(42)
    engine = create_engine(DEMO_ADMIN_URL)

    with engine.begin() as conn:
        conn.execute(text("CREATE SCHEMA IF NOT EXISTS demo;"))

        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS demo.customers (
                id SERIAL PRIMARY KEY,
                name VARCHAR(255) NOT NULL,
                email VARCHAR(255) NOT NULL UNIQUE,
                city VARCHAR(255) NOT NULL,
                created_at TIMESTAMP NOT NULL
            );
        """))

        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS demo.products (
                id SERIAL PRIMARY KEY,
                name VARCHAR(255) NOT NULL,
                category VARCHAR(255) NOT NULL,
                price NUMERIC(10, 2) NOT NULL
            );
        """))

        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS demo.orders (
                id SERIAL PRIMARY KEY,
                customer_id INT NOT NULL REFERENCES demo.customers(id) ON DELETE CASCADE,
                order_date DATE NOT NULL,
                status VARCHAR(50) NOT NULL
            );
        """))

        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS demo.order_items (
                id SERIAL PRIMARY KEY,
                order_id INT NOT NULL REFERENCES demo.orders(id) ON DELETE CASCADE,
                product_id INT NOT NULL REFERENCES demo.products(id) ON DELETE CASCADE,
                quantity INT NOT NULL
            );
        """))

        conn.execute(text(
            "TRUNCATE TABLE demo.order_items, demo.orders, demo.products, demo.customers RESTART IDENTITY CASCADE;"
        ))

        base_dt = datetime(2026, 1, 1, 10, 0, 0)
        customers = []
        for i in range(1, 51):
            fname = random.choice(FIRST_NAMES)
            lname = random.choice(LAST_NAMES)
            name = f"{fname} {lname}"
            email = f"{fname.lower()}.{lname.lower()}.{i}@example.in"
            city = random.choice(INDIAN_CITIES)
            created_at = base_dt + timedelta(days=random.randint(0, 300))
            customers.append({"name": name, "email": email, "city": city, "created_at": created_at})

        conn.execute(
            text("INSERT INTO demo.customers (name, email, city, created_at) VALUES (:name, :email, :city, :created_at)"),
            customers,
        )

        products = []
        for i in range(1, 31):
            p_name = f"{random.choice(PRODUCT_ADJECTIVES)} {random.choice(PRODUCT_NOUNS)} {i}"
            category = random.choice(CATEGORIES)
            price = round(random.uniform(199.0, 24999.0), 2)
            products.append({"name": p_name, "category": category, "price": price})

        conn.execute(
            text("INSERT INTO demo.products (name, category, price) VALUES (:name, :category, :price)"),
            products,
        )

        base_date = date(2026, 1, 1)
        orders = []
        for _ in range(300):
            orders.append({
                "customer_id": random.randint(1, 50),
                "order_date": base_date + timedelta(days=random.randint(0, 330)),
                "status": random.choice(ORDER_STATUSES),
            })

        conn.execute(
            text("INSERT INTO demo.orders (customer_id, order_date, status) VALUES (:customer_id, :order_date, :status)"),
            orders,
        )

        order_items = []
        for order_id in range(1, 301):
            num_items = random.choices([1, 2, 3, 4], weights=[15, 45, 25, 15])[0]
            for product_id in random.sample(range(1, 31), num_items):
                order_items.append({
                    "order_id": order_id,
                    "product_id": product_id,
                    "quantity": random.randint(1, 5),
                })

        conn.execute(
            text("INSERT INTO demo.order_items (order_id, product_id, quantity) VALUES (:order_id, :product_id, :quantity)"),
            order_items,
        )

        conn.execute(text("GRANT SELECT ON ALL TABLES IN SCHEMA demo TO qs_reader;"))

        for table in ("customers", "products", "orders", "order_items"):
            count = conn.execute(text(f"SELECT COUNT(*) FROM demo.{table}")).scalar_one()
            print(f"demo.{table}: {count}")


if __name__ == "__main__":
    seed_database()
