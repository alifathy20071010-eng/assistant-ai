Assistant.AI - برنامج التحكم من بعد (نسخة 1)

اللي هيحصل: برنامج بيتثبت على جهازك، وأنا (من عندي) أبعتله أوامر PowerShell تتنفذ على جهازك.
كل أمر بيظهر قدامك على الشاشة قبل ما يتنفذ، وفيه زرار STOP أحمر بيوقف كل حاجة فوراً.
الاتصال بيعدي على سيرفر مجاني (Supabase) وكل الكلام متشفّر، السيرفر مش بيشوف حاجة مفهومة.

الملفات (لازم كلها في نفس الفولدر، مثلاً C:\AssistantAI):
assistant_agent.py   agent_core.py   relay.py   build.bat   requirements.txt   supabase_setup.sql
(لو الملفات وصلتك بنهاية .txt شيل الـ .txt من الاسم، مثلاً assistant_agent.py.txt تبقى assistant_agent.py. بالنسبة لـ build.bat و requirements.txt و supabase_setup.sql نفس الكلام.)

الجزء 1: إنشاء Supabase (مرة واحدة، حوالي 5 دقايق)
1. ادخل supabase.com واضغط Start your project، وسجّل بحساب جوجل أو GitHub.
2. اضغط New project.
   - Name: اكتب assistant
   - Database Password: اضغط Generate a password وخزّنه في أي مكان (مش هنحتاجه تاني).
   - Region: اختار أقرب واحدة (مثلاً Frankfurt).
   - اضغط Create new project واستنى دقيقتين لحد ما يخلص.
3. من القايمة اللي على الشمال اضغط SQL Editor، وبعدين New query.
4. افتح ملف supabase_setup.sql بالـ Notepad، اعمل Ctrl+A ثم Ctrl+C، وارجع الصق في Supabase (Ctrl+V).
5. اضغط Run. لازم تظهر "Success. No rows returned". (لو ظهر خطأ صوّره وابعتهولي.)
6. اضغط على أيقونة الترس Project Settings، وبعدين API Keys (أو API).
   - انسخ Project URL (شكله https://xxxx.supabase.co).
   - انسخ المفتاح اللي اسمه anon (أو Publishable key، بيبدأ بـ sb_publishable أو eyJ).
   تحذير مهم: متنسخش المفتاح اللي اسمه service_role أو secret أبداً.

الجزء 2: بناء البرنامج
1. ثبّت Python لو مش مثبت (python.org، وعلّم على Add python.exe to PATH).
2. دبل كليك على build.bat. استنى كام دقيقة لحد ما تظهر كلمة DONE.
3. هيتعمل اختصار على سطح المكتب اسمه "Assistant.AI Agent".
(لو Windows Defender حذّر: More info ثم Run anyway. ده عشان البرنامج مش موقّع، وانت اللي بنيته بنفسك.)

الجزء 3: التشغيل والربط
1. افتح "Assistant.AI Agent".
2. في خانة 1 الصق Project URL والمفتاح، واضغط Save + Test connection. لازم تظهر رسالة "الاتصال شغال".
3. في خانة 2 اضغط Create pairing code. هيظهر كود ونص طويل (بيتنسخ لوحده). ابعتلي النص ده في الشات.
4. أنا هبدأ الربط، وهيظهر عندك صندوق فيه "رقم التحقق" (6 أرقام). أنا هبعتلك نفس الرقم.
   اضغط Yes (Allow) بس لو الرقمين متطابقين. لو مختلفين اضغط No.
5. خلاص. شريط الحالة فوق هيبقى "Paired".

الأمان والتحكم:
- كل أمر بيتسجل في Audit log على الشاشة وفي ملف audit.log (في %APPDATA%\AssistantAI).
- STOP: بيوقف أي أمر شغال ويقفل التحكم من بعد لحد ما تدوس Pause / Resume.
- "Ask me before EVERY command": علّم عليها لو عايز توافق على كل أمر لوحدة.
- Unpair: بتشيل صلاحيتي نهائياً. ولو قفلت البرنامج بيقف التحكم.
- البرنامج مش بيشتغل لوحده مع ويندوز ومش بيستخبى. لازم تفتحه إنت.
- كود الربط بيشتغل 10 دقايق ولمرة واحدة بس. متبعتوش لحد غيري.
- سيرفر Supabase المجاني بيتوقف لو محدش استخدمه أسبوع. تدخل الموقع وتدوس Restore.

لو حصلت مشكلة: صوّر الشاشة (أو رسالة الخطأ في build.bat) وابعتها.
