# Bo‘sh vaqt bron tizimi (Telegram Mini App)

- `frontend/index.html` — faqat **mijozlar** uchun (Telegram Mini App ichida ochiladi).
- `frontend/admin.html` — **admin** va **server egasi** uchun, alohida manzilda: `https://<netlify-sayt>/admin.html`. Mini App ichida hech qayerda havola yo‘q.

## Rollar
1. **Server egasi (super admin)** — `SUPER_LOGIN` / `SUPER_PASS` (Render Environment) bilan `admin.html` da «Server egasi» orqali kiradi, adminlar yaratadi, parolini almashtiradi, dostupni oladi.
2. **Admin** — server egasi bergan login/parol bilan kiradi: servis yaratadi, bo‘sh vaqt qo‘shadi, bronlarni (mijoz ismi va telefon raqami bilan) ko‘radi va bekor qiladi.
3. **Mijoz** — Telegram orqali avtomatik kiradi (initData tekshiriladi), birinchi kirishda telefon raqamini beradi, servislarni ko‘radi, band qiladi va bekor qiladi. Birinchi bosgan mijozga joy tegadi.

Vaqt bo‘shaganda (mijoz yoki admin bekor qilsa yoki admin yangi vaqt qo‘shsa) barcha mijozlarga bot orqali xabar boradi.

## 1. Backend → Render
1. `backend/` papkani GitHub repoga yuklang.
2. Render > New > Web Service. Build: `pip install -r requirements.txt`, Start: `uvicorn main:app --host 0.0.0.0 --port $PORT`.
3. Environment:
   - `BOT_TOKEN` — Telegram bot tokeni.
   - `WEBAPP_URL` — Netlify frontend manzili.
   - `SUPER_LOGIN` va `SUPER_PASS` — server egasi login/paroli.
   - `SECRET_KEY` — uzun, tasodifiy maxfiy kalit.
   - `DATABASE_URL` — PostgreSQL'ning haqiqiy connection string'i. `...` yoki namuna matn qo'ymang.

### DATABASE_URL xatosini tuzatish
1. Render Dashboard'da PostgreSQL database yarating (yoki Neon'dagi PostgreSQL bazadan foydalaning).
2. Database sahifasidagi **Connections** bo'limidan connection string'ni nusxalang.
3. Web Service → **Environment** → `DATABASE_URL` qiymatiga to'liq connection string'ni joylang.
4. Render Web Service va PostgreSQL bir Render workspace/region'da bo'lsa, odatda Internal Database URL ishlatiladi. Tashqi Neon bazasi bo'lsa, provider bergan connection string'dan foydalaning.
5. Save Changes → Manual Deploy → Deploy latest commit.
6. URL'ni chatga yubormang; unda baza paroli bor.

## 2. Frontend → Netlify
1. `frontend/index.html` va `frontend/admin.html` ichidagi `API` ga Render manzilini yozing.
2. `frontend` papkani Netlify'ga yuklang.

## 3. BotFather
`/newapp` yoki `/setmenubutton` orqali faqat `index.html` manzilini (Netlify asosiy manzili) ulang.

## Postgres (majburiy, aks holda ma’lumot o‘chadi)
Render free'da SQLite fayli har deployda o‘chadi. neon.tech da bepul baza oching va connection string ni `DATABASE_URL` ga qo‘ying.
