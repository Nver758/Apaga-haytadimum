# ԱՊԱԳԱ․ «Կրթությունից աշխատանք՝ մեկ քայլ» ծրագրի հայտերի համակարգ

Այս փաթեթում կան հայերեն հանրային կայքը, քայլերով լրացվող հայտը, ուսանողի անձնական էջը և աշխատակիցների կառավարման վահանակը։ Ներառված են նաև տվյալների բազան, մասնավոր ֆայլային պահոցը, ինքնաշխատ թարմացվող .xlsx ֆայլը, Telegram-ի ծանուցումները և էլ. նամակները։ Առաքումները կատարվում են բազայում պահվող հերթով։

## Տեխնոլոգիա և շեղում առաջարկված stack-ից

| Առաջարկված | Իրականացված | Պատճառ |
|---|---|---|
| Django LTS | **Flask 3.1** (սերվերային էջեր, քիչ JavaScript) | Կառուցման միջավայրում Django չկար, իսկ փաթեթների տեղադրումն արգելված էր։ Ընտրվեց այնպիսի stack, որ համակարգը հնարավոր լինի իրականում գործարկել և փորձարկել։ |
| PostgreSQL | **SQLite (WAL)** մշտական սկավառակի վրա | PostgreSQL-ի Python դրայվեր չկար։ SQL-ը պարզ է և տեղափոխելի, բայց **PostgreSQL-ի adapter-ը իրականացված ու փորձարկված չէ**։ |
| Մասնավոր S3 | **Մասնավոր տեղական պահոց** (`LocalStorage`) մշտական սկավառակի վրա | boto3 չկար։ Պահոցի ինտերֆեյսը առանձնացված է (`app/storage.py`), բայց **S3 backend-ը իրականացված չէ**։ |
| openpyxl, առանձին worker | openpyxl, `python manage.py worker` | Համապատասխանում է առաջարկին։ |

Ինչ է նշանակում SQLite-ի ընտրությունը․ web-ը և worker-ը պետք է աշխատեն **նույն մեքենայի վրա, նույն մշտական սկավառակով** (տես `start.sh`)։ 600+ հայտի համար սա բավարար է․ 600 հայտի ուղարկումը և Excel-ի գեներացումը չափվել են (տես `docs/TEST_REPORT.md`)։ Մի քանի սերվերով հորիզոնական ընդլայնման համար պետք է ավելացնել PostgreSQL և S3 backend-ներ։

## Կառուցվածք

```
app/
  __init__.py        հավելվածի ստեղծում, անվտանգության header-ներ, CSRF
  config.py          միջավայրի փոփոխականներ (.env.example)
  db.py              SQLite, transaction-ներ, migration-ներ
  migrations/        SQL migration-ներ
  seed.py            28 ուղղություն (չհրապարակված), 2027 նախնական ընդունելություն, հարցեր, էջեր
  rules.py           ընդունելության վիճակ, համապատասխանություն, հարցաշարի ստուգում
  applications.py    սևագիր, ուղարկում (մեկ transaction + outbox), revision-ներ, կարգավիճակներ, անանունացում
  files.py           կցորդների ստուգում (magic bytes, Pillow, pypdf, ակտիվ PDF), նախադիտում, ClamAV
  storage.py         մասնավոր պահոց
  outbox.py          առաքման հերթ (lease, backoff, retry_after)
  worker.py          worker, պարբերական համեմատություն
  integrations/      excel.py, telegram.py, email.py
  public.py applicant.py admin.py   էջեր
  templates/ static/
manage.py            հրամաններ (init, create-admin, worker, backup, restore, retention ...)
tests/               ընդունման, էլփոստի և browser փորձարկումներ
docs/                ադմին ուղեցույց, փորձարկման հաշվետվություն, քաղաքականության/պայմանների նախագծեր
```

Տվյալային էությունները համապատասխանում են առաջադրանքի ցանկին․ `settings` (FoundationProfile), `page_content`, `intakes`, `rule_versions` (IntakeRuleVersion), `universities`, `specialties`, `intake_specialties`, `applicants`, `applications`, `application_revisions`, `fields` (FieldDefinition), `form_versions`, պատասխանները՝ `answers_json` և revision-ների մեջ, `attachments`, `consents`, `review_notes`, `status_history`, `info_requests`, `outbox` (OutboxEvent/IntegrationDelivery), `excel_artifacts`, `audit_log`։

## Տեղական մեկնարկ

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env      # զարգացման համար՝ APP_ENV=development, EMAIL_BACKEND=file, SCANNER=dev-skip, COOKIE_SECURE=false
python manage.py init                       # migration-ներ + սկզբնական տվյալներ
python manage.py create-admin you@apagafoundation.am --name "Անուն Ազգանուն"
python manage.py run --port 8000            # http://localhost:8000, վահանակ՝ /admin
python manage.py worker                     # առանձին տերմինալում
```

`EMAIL_BACKEND=file` ռեժիմում մուտքի կոդերը և նամակները պահվում են `var/mail/*.eml` ֆայլերում։

Փորձարկումներ․

```bash
python -m pytest -q                 # սերվերային և browser փորձարկումներ (Chrome/Chromium պետք է լինի)
```

## Տեղակայում հոսթինգում (օր․ Render)

1. Render-ում ընտրիր **New → Blueprint** և այս repository-ն։ `render.yaml`-ը սահմանում է անվճար նախադիտման ծառայություն։ Ձեռքով ստեղծելիս ընտրիր **Web Service**, Language՝ **Python 3**, Root Directory՝ դատարկ, Build Command՝ `pip install -r requirements.txt`, Start Command՝ `bash start.sh`, Health Check Path՝ `/healthz`։ Python-ի տարբերակը սահմանված է `.python-version`-ում։
2. Միացրու **Persistent Disk**, օր․ `/var/data`։ `DATABASE_PATH`-ը և `STORAGE_ROOT`-ը պետք է լինեն այդ սկավառակի վրա։ Render-ի սովորական ֆայլային համակարգը redeploy-ից հետո մաքրվում է, և հայտերը կկորչեն։
3. Միջավայրի փոփոխականները լրացրու `.env.example`-ի հիման վրա։ `SECRET_KEY`-ը պետք է լինի պատահական։
4. `bash start.sh`-ը ինքնաշխատ գործարկում է `python manage.py init`-ը, ապա worker-ը և gunicorn-ը։ Կրկնակի մեկնարկը պահպանում է խմբագրված էջերն ու տվյալները։ Սկզբնական ադմին ստեղծելու համար սերվերի միջավայրում սահմանիր `ADMIN_EMAIL` և առնվազն 12 նիշանոց `ADMIN_PASSWORD`։ Արդեն եղած աշխատակիցները չեն փոփոխվում։ Կարող ես նաև Shell-ից գործարկել `python manage.py create-admin ...`։
5. ClamAV․ գործարկիր `clamd` (օր․ նույն կոնտեյներում կամ մասնավոր ծառայություն) և սահմանիր `SCANNER=clamd`։ Առանց սկաների (`SCANNER=none`) կցորդները մնում են կարանտինում և չեն տրամադրվում դիտարկողներին։ `dev-skip`-ը արգելված է `APP_ENV=production` ռեժիմում։
6. HTTPS-ը ապահովում է հոսթինգը․ `COOKIE_SECURE=true`, `TRUST_PROXY=true`։
7. Կարգավորիր պարբերական պահուստ (cron/Render Cron Job, նույն սկավառակով)՝ `python manage.py backup`։ Պատրաստի ֆայլը պատճենիր սերվերից դուրս։

Մեկ instance-ի սահմանափակում․ SQLite + տեղական սկավառակ կոնֆիգուրացիայով մի գործարկիր մի քանի web instance։

Blueprint-ի նախադիտումը պահպանում է սկզբնական ընդունելության «Նախագիծ» վիճակը։ Անվճար ծառայությունը չունի մշտական սկավառակ։ Իրական ընդունելություն բացելուց առաջ անհրաժեշտ են տվյալների մշտական պահպանումը և էլ. նամակների իրական ուղարկման կապը։ `SCANNER=none` դեպքում վերբեռնված կցորդները մնում են կարանտինում, մինչև միացվի սկաները։ Telegram-ի ուղարկումը սկզբում անջատված է։

### Մուտքի կոդերի ուղարկում Render-ում

Render Free-ը արգելափակում է SMTP-ի 25, 465 և 587 պորտերը։ Նախադիտման `render.yaml`-ը սահմանում է `EMAIL_BACKEND=resend`, որը նամակներն ուղարկում է HTTPS API-ով։ Render-ի Environment բաժնում ավելացրու `RESEND_API_KEY` և `EMAIL_FROM`։ Ուղարկողի հասցեի դոմենը պետք է հաստատված լինի Resend-ում։ Թեստային `resend.dev` ուղարկողով հասանելի ստացողները սահմանափակ են։ [Render Free-ի սահմանափակումներ](https://render.com/docs/free)։ [Resend-ի ուղարկման API](https://resend.com/docs/api-reference/emails/send-email)։

Resend-ի սխալի կամ բացակայող բանալու դեպքում կայքը ցույց է տալիս ուղարկման խնդիր և պահում է մուտքի էջը։ Չուղարկված կոդը հեռացվում է, որպեսզի հնարավոր լինի կրկին փորձել։ Տեղական զարգացման `EMAIL_BACKEND=file` ռեժիմը պահում է `.eml` ֆայլեր։ Render-ում և production միջավայրում այն չի կիրառվում որպես իրական ուղարկում։

Render-ի տված հասցեն ավտոմատ օգտագործվում է նամակներում՝ `RENDER_EXTERNAL_URL`-ից։ Սեփական դոմենի դեպքում սահմանիր `PUBLIC_BASE_URL`։

## Պահուստավորում և վերականգնում

```bash
python manage.py backup                    # var/backups/apaga-backup-<UTC>.tar.gz (բազա SQLite backup API-ով + բոլոր ֆայլերը)
python manage.py restore FILE.tar.gz       # սերվերը և worker-ը նախապես կանգնեցրու
```

- Backup-ը ստեղծում է բազայի համահունչ snapshot աշխատող համակարգից։
- Restore-ը ստուգում է `PRAGMA integrity_check`-ը, իսկ նախկին բազան և պահոցը պահում է `*.before-restore-<ts>` անուններով։
- Պահուստների ժամկետը կարգավորվում է վահանակում («Պահպանման ժամկետներ» → «Պահուստներ»)։ Հին արխիվները ջնջվում են backup-ի ժամանակ։
- Վերականգնման իրական փորձարկում՝ `tests/test_acceptance.py::test_16`։ Բազան և պահոցը ջնջվում են, վերականգնվում են պահուստից, և ստուգվում են ֆայլերի sha256-ները։
- Excel-ը բազայի կամ կցորդների պահուստի փոխարինիչ չէ։

## Անհրաժեշտ արտաքին հաշիվներ

| Ծառայություն | Ինչի համար | Կարգավիճակ |
|---|---|---|
| Հոսթինգ մշտական սկավառակով | հավելված, բազա, ֆայլեր | պետք է ընտրել, փաստագրել տվյալների երկիրը |
| Resend HTTPS API կամ SMTP | մուտքի կոդեր, հաստատումներ | **կապակցված չէ**, անհրաժեշտ են բանալի և հաստատված ուղարկող |
| Telegram բոտ (@BotFather) + մասնավոր խումբ | ծանուցումներ | **կապակցված չէ** (փորձարկված է կեղծ API-ով) |
| ClamAV (clamd) | վնասաբեր ֆայլերի ստուգում | **կապակցված չէ** (կոդը կա, իրական clamd-ով չի փորձարկվել) |
| Դոմեն + HTTPS | հանրային հասցե | պետք է կարգավորել |
| Պահուստների արտաքին պահոց | աղետից վերականգնում | պետք է ընտրել |

## Անվտանգության ամփոփում

- Դերեր՝ ուսանող / դիտարկող / ծրագրի կառավարիչ / ադմինիստրատոր, և ընդունելության շրջանակ։ Բոլոր իրավունքները ստուգվում են սերվերում։
- Ուսանողը մուտք է գործում մեկանգամյա կոդով։ Կոդի ժամկետը, փորձերի քանակը, կրկնակի ուղարկման դադարը և ժամային ու IP սահմանները կարգավորվում են։ Session-ները պահվում են սերվերում, cookie-ները՝ HttpOnly/SameSite/Secure։
- Աշխատակիցների համար՝ scrypt գաղտնաբառ, TOTP երկփուլ հաստատում, 5 սխալ փորձից հետո արգելափակում և ելք։
- CSRF պաշտպանություն բոլոր POST հարցումներում, խիստ CSP (inline script/style չկա), autoescape, X-Frame-Options, nosniff։
- Ֆայլերը տրամադրվում են հավելվածի միջոցով յուրաքանչյուր հարցման ժամանակ իրավունքի ստուգումից հետո։ Հղումը ստորագրված է և գործում է 5 րոպե։ Հանրային URL չկա։
- Telegram token-ը և chat ID-ները միայն սերվերի միջավայրում են։ Սխալների մատյաններում անձնական տվյալներ չեն գրվում։
- Excel-ում բոլոր օգտատիրոջ տեքստերը գրվում են որպես տեքստ (ոչ բանաձև)։ CSV-ում վտանգավոր սկիզբ ունեցող արժեքներից առաջ դրվում է `'`։
