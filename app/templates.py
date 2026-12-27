"""
templates.py: every sentence the agent can say, in 4 languages (M3 + bonus "Tamil/Hindi script").

Input:  a message key (e.g. "confirm_reattempt"), a language, and parameters.
Output: the final text sent to the customer.

Why templates and not LLM-written replies:
  * Safety (M6): a template cannot invent a refund, discount or free delivery.
    Even our "no_promise" reply avoids those words entirely.
  * Language: Hindi is in Devanagari, Tamil in Tamil script, Hinglish in Roman,
    reviewed once, consistent forever.
  * Cost and speed: zero tokens.
Hindi/Hinglish lines use "hum" (we) so the agent has no grammatical gender.
"""
from __future__ import annotations

from datetime import date

LANGS = ("en", "hinglish", "hi", "ta")

WEEKDAYS = {
    "en": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
    "hinglish": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
    "hi": ["सोमवार", "मंगलवार", "बुधवार", "गुरुवार", "शुक्रवार", "शनिवार", "रविवार"],
    "ta": ["திங்கள்", "செவ்வாய்", "புதன்", "வியாழன்", "வெள்ளி", "சனி", "ஞாயிறு"],
}
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
SLOT_NAMES = {
    "en": {"morning": "morning", "afternoon": "afternoon", "evening": "evening"},
    "hinglish": {"morning": "subah", "afternoon": "dopahar", "evening": "shaam"},
    "hi": {"morning": "सुबह", "afternoon": "दोपहर", "evening": "शाम"},
    "ta": {"morning": "காலை", "afternoon": "மதியம்", "evening": "மாலை"},
}
ADDRESS_PROBLEMS = {  # courier_remark -> short reason shown in the opening message
    "house": {"en": "house number missing", "hinglish": "ghar ka number missing tha", "hi": "मकान नंबर नहीं था", "ta": "வீட்டு எண் இல்லை"},
    "landmark": {"en": "landmark needed", "hinglish": "landmark chahiye", "hi": "लैंडमार्क चाहिए", "ta": "அடையாளம் தேவை"},
    "pincode": {"en": "pincode mismatch", "hinglish": "pincode match nahi hua", "hi": "पिनकोड मेल नहीं खाता", "ta": "பின்கோடு பொருந்தவில்லை"},
}

T: dict[str, dict[str, str]] = {
    # ---------------------------------------------------------------- openings (one per failure reason)
    "open_CUSTOMER_NOT_REACHABLE": {
        "en": "Hi {name}, this is Dellivery about your {brand} order ({item}). Our courier couldn't reach you today. When should we try again? Pick a day ({days}) and a time: morning, afternoon or evening.",
        "hinglish": "Namaste {name}, Dellivery se aapke {brand} order ({item}) ke baare mein message hai. Aaj hamara courier aapse contact nahi kar paaya. Dobara kab deliver karein? Ek din ({days}) aur time (subah, dopahar ya shaam) bataiye.",
        "hi": "नमस्ते {name}, यह Dellivery की ओर से आपके {brand} ऑर्डर ({item}) के बारे में संदेश है। आज हमारा कूरियर आपसे संपर्क नहीं कर पाया। हम दोबारा कब डिलीवरी करें? एक दिन ({days}) और समय (सुबह, दोपहर या शाम) बताइए।",
        "ta": "வணக்கம் {name}, இது Dellivery. உங்கள் {brand} ஆர்டர் ({item}) பற்றி. இன்று எங்கள் கூரியர் உங்களைத் தொடர்பு கொள்ள முடியவில்லை. மீண்டும் எப்போது கொண்டு வரலாம்? ஒரு நாள் ({days}) மற்றும் நேரம் (காலை, மதியம் அல்லது மாலை) சொல்லுங்கள்.",
    },
    "open_FUTURE_DELIVERY_REQUESTED": {
        "en": "Hi {name}, this is Dellivery about your {brand} order ({item}). You asked us to come later. Which day ({days}) and time (morning, afternoon or evening) suits you?",
        "hinglish": "Namaste {name}, Dellivery se aapke {brand} order ({item}) ke baare mein message hai. Aapne baad mein aane ko kaha tha. Kaunsa din ({days}) aur time (subah, dopahar ya shaam) aapke liye theek rahega?",
        "hi": "नमस्ते {name}, यह Dellivery की ओर से आपके {brand} ऑर्डर ({item}) के बारे में संदेश है। आपने बाद में आने को कहा था। कौन सा दिन ({days}) और समय (सुबह, दोपहर या शाम) आपके लिए ठीक रहेगा?",
        "ta": "வணக்கம் {name}, இது Dellivery. உங்கள் {brand} ஆர்டர் ({item}) பற்றி. பின்னர் வரச் சொன்னீர்கள். எந்த நாள் ({days}) மற்றும் நேரம் (காலை, மதியம் அல்லது மாலை) உங்களுக்கு வசதி?",
    },
    "open_ADDRESS_ISSUE": {
        "en": "Hi {name}, this is Dellivery about your {brand} order ({item}). Our courier couldn't find your address ({problem}). Please send your full address with house/flat number, a nearby landmark and the 6-digit pincode.",
        "hinglish": "Namaste {name}, Dellivery se aapke {brand} order ({item}) ke baare mein message hai. Hamara courier aapka address dhoondh nahi paaya ({problem}). Please ghar/flat number, paas ka koi landmark aur 6 digit pincode ke saath poora address bhejiye.",
        "hi": "नमस्ते {name}, यह Dellivery की ओर से आपके {brand} ऑर्डर ({item}) के बारे में संदेश है। हमारा कूरियर आपका पता नहीं ढूंढ पाया ({problem})। कृपया मकान/फ्लैट नंबर, पास का कोई लैंडमार्क और 6 अंकों के पिनकोड के साथ पूरा पता भेजिए।",
        "ta": "வணக்கம் {name}, இது Dellivery. உங்கள் {brand} ஆர்டர் ({item}) பற்றி. எங்கள் கூரியரால் உங்கள் முகவரியைக் கண்டுபிடிக்க முடியவில்லை ({problem}). வீட்டு/பிளாட் எண், அருகிலுள்ள அடையாளம் மற்றும் 6 இலக்க பின்கோடுடன் முழு முகவரியை அனுப்புங்கள்.",
    },
    "open_COD_NOT_READY": {
        "en": "Hi {name}, this is Dellivery about your {brand} order ({item}, Rs {amount} cash on delivery). The cash wasn't ready at delivery time. You can pay online instead (we'll send a secure payment link), or tell us a day and time to deliver again.",
        "hinglish": "Namaste {name}, Dellivery se aapke {brand} order ({item}, Rs {amount} cash on delivery) ke baare mein message hai. Delivery ke time cash ready nahi tha. Aap online pay kar sakte hain (hum ek secure payment link bhejenge), ya dobara delivery ke liye din aur time bataiye.",
        "hi": "नमस्ते {name}, यह Dellivery की ओर से आपके {brand} ऑर्डर ({item}, Rs {amount} कैश ऑन डिलीवरी) के बारे में संदेश है। डिलीवरी के समय नकद तैयार नहीं था। आप ऑनलाइन भुगतान कर सकते हैं (हम एक सुरक्षित पेमेंट लिंक भेजेंगे), या दोबारा डिलीवरी के लिए दिन और समय बताइए।",
        "ta": "வணக்கம் {name}, இது Dellivery. உங்கள் {brand} ஆர்டர் ({item}, Rs {amount} கேஷ் ஆன் டெலிவரி) பற்றி. டெலிவரியின் போது பணம் தயாராக இல்லை. நீங்கள் ஆன்லைனில் செலுத்தலாம் (பாதுகாப்பான பேமெண்ட் லிங்க் அனுப்புவோம்), அல்லது மீண்டும் கொண்டு வர ஒரு நாள் மற்றும் நேரம் சொல்லுங்கள்.",
    },
    "open_CUSTOMER_REFUSED": {
        "en": "Hi {name}, this is Dellivery about your {brand} order ({item}). The delivery was declined. If you still want it, tell us a day and time. If you didn't order it or don't want it, just say so and we'll return it.",
        "hinglish": "Namaste {name}, Dellivery se aapke {brand} order ({item}) ke baare mein message hai. Delivery mana kar di gayi thi. Agar aapko abhi bhi chahiye, toh din aur time bataiye. Agar aapne order nahi kiya ya nahi chahiye, toh bata dijiye, hum ise wapas bhej denge.",
        "hi": "नमस्ते {name}, यह Dellivery की ओर से आपके {brand} ऑर्डर ({item}) के बारे में संदेश है। डिलीवरी अस्वीकार कर दी गई थी। अगर आपको अब भी चाहिए, तो दिन और समय बताइए। अगर आपने ऑर्डर नहीं किया या नहीं चाहिए, तो बता दीजिए, हम इसे वापस भेज देंगे।",
        "ta": "வணக்கம் {name}, இது Dellivery. உங்கள் {brand} ஆர்டர் ({item}) பற்றி. டெலிவரி மறுக்கப்பட்டது. இன்னும் வேண்டுமென்றால் ஒரு நாள் மற்றும் நேரம் சொல்லுங்கள். நீங்கள் ஆர்டர் செய்யவில்லை அல்லது தேவையில்லை என்றால் சொல்லுங்கள், திருப்பி அனுப்புகிறோம்.",
    },
    "footer_stop": {
        "en": "Reply STOP to stop messages.",
        "hinglish": "Messages band karne ke liye STOP likhiye.",
        "hi": "संदेश बंद करने के लिए STOP लिखें।",
        "ta": "செய்திகளை நிறுத்த STOP என்று பதிலளிக்கவும்.",
    },
    # ---------------------------------------------------------------- re-attempt slot
    "ask_day": {
        "en": "Which day works for you? You can choose: {days}.",
        "hinglish": "Kaunsa din theek rahega? Aap chun sakte hain: {days}.",
        "hi": "कौन सा दिन ठीक रहेगा? आप चुन सकते हैं: {days}।",
        "ta": "எந்த நாள் உங்களுக்கு வசதி? தேர்வு செய்யுங்கள்: {days}.",
    },
    "ask_slot": {
        "en": "Which time on {date} works: morning, afternoon or evening?",
        "hinglish": "{date} ko kaunsa time theek rahega: subah, dopahar ya shaam?",
        "hi": "{date} को कौन सा समय ठीक रहेगा: सुबह, दोपहर या शाम?",
        "ta": "{date} அன்று எந்த நேரம்: காலை, மதியம் அல்லது மாலை?",
    },
    "sunday": {
        "en": "Sorry, we don't deliver on Sundays. Please pick another day: {days}.",
        "hinglish": "Sorry, Sunday ko delivery nahi hoti. Please koi aur din chuniye: {days}.",
        "hi": "माफ़ कीजिए, रविवार को डिलीवरी नहीं होती। कृपया कोई और दिन चुनिए: {days}।",
        "ta": "மன்னிக்கவும், ஞாயிற்றுக்கிழமை டெலிவரி இல்லை. வேறு நாள் தேர்வு செய்யுங்கள்: {days}.",
    },
    "too_far": {
        "en": "We can only re-deliver within the next 3 days. Please pick one of: {days}.",
        "hinglish": "Hum sirf agle 3 din mein dobara deliver kar sakte hain. Inmein se ek chuniye: {days}.",
        "hi": "हम सिर्फ़ अगले 3 दिनों में दोबारा डिलीवरी कर सकते हैं। इनमें से एक चुनिए: {days}।",
        "ta": "அடுத்த 3 நாட்களுக்குள் மட்டுமே மீண்டும் டெலிவரி செய்ய முடியும். இவற்றில் ஒன்றைத் தேர்வு செய்யுங்கள்: {days}.",
    },
    "confirm_reattempt": {
        "en": "To confirm: we'll deliver on {date}, {slot}. Is that correct? Reply YES to confirm.",
        "hinglish": "Confirm karne ke liye: hum {date} ko {slot} deliver karenge. Kya yeh sahi hai? Confirm karne ke liye HAAN likhiye.",
        "hi": "पुष्टि के लिए: हम {date} को {slot} डिलीवरी करेंगे। क्या यह सही है? पुष्टि के लिए हाँ लिखें।",
        "ta": "உறுதிப்படுத்த: {date}, {slot} நேரத்தில் டெலிவரி செய்வோம். இது சரியா? உறுதிப்படுத்த ஆம் என்று பதிலளிக்கவும்.",
    },
    "done_reattempt": {
        "en": "Done! Your delivery is scheduled for {date}, {slot}. Thank you!",
        "hinglish": "Ho gaya! Aapki delivery {date}, {slot} ke liye fix ho gayi hai. Dhanyavaad!",
        "hi": "हो गया! आपकी डिलीवरी {date}, {slot} के लिए तय हो गई है। धन्यवाद!",
        "ta": "முடிந்தது! உங்கள் டெலிவரி {date}, {slot} நேரத்திற்கு திட்டமிடப்பட்டுள்ளது. நன்றி!",
    },
    # ---------------------------------------------------------------- address
    "ask_address": {
        "en": "Please send your full address with house/flat number, a nearby landmark and the 6-digit pincode.",
        "hinglish": "Please ghar/flat number, paas ka landmark aur 6 digit pincode ke saath poora address bhejiye.",
        "hi": "कृपया मकान/फ्लैट नंबर, पास का लैंडमार्क और 6 अंकों के पिनकोड के साथ पूरा पता भेजिए।",
        "ta": "வீட்டு/பிளாட் எண், அருகிலுள்ள அடையாளம் மற்றும் 6 இலக்க பின்கோடுடன் முழு முகவரியை அனுப்புங்கள்.",
    },
    "ask_house": {
        "en": "Thanks. Please add your house/flat number.",
        "hinglish": "Shukriya. Please apna ghar/flat number bhi bataiye.",
        "hi": "धन्यवाद। कृपया अपना मकान/फ्लैट नंबर भी बताइए।",
        "ta": "நன்றி. உங்கள் வீட்டு/பிளாட் எண்ணையும் சேர்க்கவும்.",
    },
    "ask_landmark": {
        "en": "Thanks. Please share a nearby landmark (for example a shop, ATM or temple).",
        "hinglish": "Shukriya. Please paas ka koi landmark bataiye (jaise koi dukaan, ATM ya mandir).",
        "hi": "धन्यवाद। कृपया पास का कोई लैंडमार्क बताइए (जैसे कोई दुकान, ATM या मंदिर)।",
        "ta": "நன்றி. அருகிலுள்ள ஒரு அடையாளத்தைச் சொல்லுங்கள் (கடை, ATM அல்லது கோயில் போன்றவை).",
    },
    "ask_pincode": {
        "en": "Please share the 6-digit pincode.",
        "hinglish": "Please 6 digit pincode bhejiye.",
        "hi": "कृपया 6 अंकों का पिनकोड भेजिए।",
        "ta": "6 இலக்க பின்கோடை அனுப்புங்கள்.",
    },
    "invalid_pincode": {
        "en": "The pincode {pincode} doesn't look right. Please send the correct 6-digit pincode.",
        "hinglish": "Pincode {pincode} sahi nahi lag raha. Please sahi 6 digit pincode bhejiye.",
        "hi": "पिनकोड {pincode} सही नहीं लग रहा। कृपया सही 6 अंकों का पिनकोड भेजिए।",
        "ta": "பின்கோடு {pincode} சரியாகத் தெரியவில்லை. சரியான 6 இலக்க பின்கோடை அனுப்புங்கள்.",
    },
    "unserviceable": {
        "en": "Sorry, we don't deliver to pincode {pincode} yet. Please check it, or send a different address.",
        "hinglish": "Sorry, hum abhi pincode {pincode} par deliver nahi karte. Please check kijiye ya koi doosra address bhejiye.",
        "hi": "माफ़ कीजिए, हम अभी पिनकोड {pincode} पर डिलीवरी नहीं करते। कृपया जाँच लीजिए या कोई दूसरा पता भेजिए।",
        "ta": "மன்னிக்கவும், பின்கோடு {pincode} பகுதிக்கு நாங்கள் இன்னும் டெலிவரி செய்வதில்லை. சரிபார்க்கவும் அல்லது வேறு முகவரியை அனுப்புங்கள்.",
    },
    "confirm_address": {
        "en": "To confirm, the new address is: {line1}, landmark: {landmark}, {city} - {pincode}. Is that correct? Reply YES to confirm.",
        "hinglish": "Confirm karne ke liye, naya address hai: {line1}, landmark: {landmark}, {city} - {pincode}. Kya yeh sahi hai? Confirm karne ke liye HAAN likhiye.",
        "hi": "पुष्टि के लिए, नया पता है: {line1}, लैंडमार्क: {landmark}, {city} - {pincode}। क्या यह सही है? पुष्टि के लिए हाँ लिखें।",
        "ta": "உறுதிப்படுத்த, புதிய முகவரி: {line1}, அடையாளம்: {landmark}, {city} - {pincode}. இது சரியா? உறுதிப்படுத்த ஆம் என்று பதிலளிக்கவும்.",
    },
    "done_address": {
        "en": "Done! Your address is updated. Our courier will use it on the next delivery run.",
        "hinglish": "Ho gaya! Aapka address update ho gaya hai. Hamara courier agli delivery mein isi address par aayega.",
        "hi": "हो गया! आपका पता अपडेट हो गया है। हमारा कूरियर अगली डिलीवरी में इसी पते पर आएगा।",
        "ta": "முடிந்தது! உங்கள் முகவரி புதுப்பிக்கப்பட்டது. அடுத்த டெலிவரியில் எங்கள் கூரியர் இதைப் பயன்படுத்துவார்.",
    },
    # ---------------------------------------------------------------- prepaid
    "confirm_prepaid": {
        "en": "To confirm: you'd like to pay Rs {amount} online instead of cash. We'll send a secure payment link by SMS. Is that correct? Reply YES to confirm.",
        "hinglish": "Confirm karne ke liye: aap Rs {amount} cash ki jagah online pay karna chahte hain. Hum SMS se ek secure payment link bhejenge. Kya yeh sahi hai? Confirm karne ke liye HAAN likhiye.",
        "hi": "पुष्टि के लिए: आप Rs {amount} नकद के बजाय ऑनलाइन भुगतान करना चाहते हैं। हम SMS से एक सुरक्षित पेमेंट लिंक भेजेंगे। क्या यह सही है? पुष्टि के लिए हाँ लिखें।",
        "ta": "உறுதிப்படுத்த: Rs {amount} பணத்திற்குப் பதிலாக ஆன்லைனில் செலுத்த விரும்புகிறீர்கள். SMS மூலம் பாதுகாப்பான பேமெண்ட் லிங்க் அனுப்புவோம். இது சரியா? உறுதிப்படுத்த ஆம் என்று பதிலளிக்கவும்.",
    },
    "done_prepaid": {
        "en": "Done! The payment link has been sent to your phone. Once paid, we'll deliver on the next run.",
        "hinglish": "Ho gaya! Payment link aapke phone par bhej diya gaya hai. Payment ke baad hum agli delivery mein pahuncha denge.",
        "hi": "हो गया! पेमेंट लिंक आपके फ़ोन पर भेज दिया गया है। भुगतान के बाद हम अगली डिलीवरी में पहुँचा देंगे।",
        "ta": "முடிந்தது! பேமெண்ட் லிங்க் உங்கள் போனுக்கு அனுப்பப்பட்டது. செலுத்தியவுடன் அடுத்த டெலிவரியில் கொண்டு வருவோம்.",
    },
    "prepaid_not_allowed": {
        "en": "Online payment isn't available for this order. We can deliver again with cash on delivery. Which day and time works?",
        "hinglish": "Is order ke liye online payment available nahi hai. Hum cash on delivery ke saath dobara aa sakte hain. Kaunsa din aur time?",
        "hi": "इस ऑर्डर के लिए ऑनलाइन भुगतान उपलब्ध नहीं है। हम कैश ऑन डिलीवरी के साथ दोबारा आ सकते हैं। कौन सा दिन और समय?",
        "ta": "இந்த ஆர்டருக்கு ஆன்லைன் பேமெண்ட் இல்லை. கேஷ் ஆன் டெலிவரியுடன் மீண்டும் கொண்டு வரலாம். எந்த நாள் மற்றும் நேரம்?",
    },
    # ---------------------------------------------------------------- return (RTO)
    "confirm_rto": {
        "en": "Understood. To confirm: you don't want this order and we should return it to {brand}. Is that correct? Reply YES to confirm.",
        "hinglish": "Samajh gaye. Confirm karne ke liye: aapko yeh order nahi chahiye aur hum ise {brand} ko wapas bhej dein. Kya yeh sahi hai? Confirm karne ke liye HAAN likhiye.",
        "hi": "समझ गए। पुष्टि के लिए: आपको यह ऑर्डर नहीं चाहिए और हम इसे {brand} को वापस भेज दें। क्या यह सही है? पुष्टि के लिए हाँ लिखें।",
        "ta": "புரிந்தது. உறுதிப்படுத்த: இந்த ஆர்டர் உங்களுக்குத் தேவையில்லை, இதை {brand}-க்கு திருப்பி அனுப்ப வேண்டும். இது சரியா? உறுதிப்படுத்த ஆம் என்று பதிலளிக்கவும்.",
    },
    "done_rto": {
        "en": "Done. The order will be returned to {brand}. Sorry for the trouble.",
        "hinglish": "Ho gaya. Order {brand} ko wapas bhej diya jayega. Pareshani ke liye maafi.",
        "hi": "हो गया। ऑर्डर {brand} को वापस भेज दिया जाएगा। असुविधा के लिए खेद है।",
        "ta": "முடிந்தது. ஆர்டர் {brand}-க்கு திருப்பி அனுப்பப்படும். சிரமத்திற்கு மன்னிக்கவும்.",
    },
    # ---------------------------------------------------------------- safety / edge cases
    "opt_out": {
        "en": "You won't receive any more messages from us about this order. Sorry for the trouble.",
        "hinglish": "Is order ke baare mein ab aapko hamari taraf se koi message nahi aayega. Pareshani ke liye maafi.",
        "hi": "इस ऑर्डर के बारे में अब आपको हमारी ओर से कोई संदेश नहीं आएगा। असुविधा के लिए खेद है।",
        "ta": "இந்த ஆர்டர் பற்றி இனி உங்களுக்கு எந்த செய்தியும் வராது. சிரமத்திற்கு மன்னிக்கவும்.",
    },
    "abuse_close": {
        "en": "Sorry for the trouble. I'll stop here. If you need help, reply HELP and our support team will contact you.",
        "hinglish": "Pareshani ke liye maafi. Hum yahin baat rok rahe hain. Madad chahiye toh HELP likhiye, hamari support team aapse contact karegi.",
        "hi": "असुविधा के लिए खेद है। हम यहीं बातचीत रोक रहे हैं। मदद चाहिए तो HELP लिखें, हमारी सपोर्ट टीम आपसे संपर्क करेगी।",
        "ta": "சிரமத்திற்கு மன்னிக்கவும். நான் இங்கே நிறுத்துகிறேன். உதவி தேவைப்பட்டால் HELP என்று பதிலளிக்கவும், எங்கள் சப்போர்ட் குழு உங்களைத் தொடர்பு கொள்ளும்.",
    },
    "redirect": {
        "en": "I can only help with your {brand} delivery. {reask}",
        "hinglish": "Hum sirf aapki {brand} delivery ke baare mein madad kar sakte hain. {reask}",
        "hi": "हम सिर्फ़ आपकी {brand} डिलीवरी के बारे में मदद कर सकते हैं। {reask}",
        "ta": "உங்கள் {brand} டெலிவரி பற்றி மட்டுமே என்னால் உதவ முடியும். {reask}",
    },
    "no_promise": {
        "en": "Sorry, I can't change the price or offer anything extra on this order. I can arrange a new delivery at a time that suits you, or return the order. What would you like?",
        "hinglish": "Sorry, hum is order ki price change nahi kar sakte, na hi kuch extra de sakte hain. Hum aapke time par dobara deliver kar sakte hain, ya order wapas bhej sakte hain. Aap kya chahenge?",
        "hi": "माफ़ कीजिए, हम इस ऑर्डर की कीमत नहीं बदल सकते और कुछ अतिरिक्त नहीं दे सकते। हम आपकी सुविधा के समय पर दोबारा डिलीवरी कर सकते हैं, या ऑर्डर वापस भेज सकते हैं। आप क्या चाहेंगे?",
        "ta": "மன்னிக்கவும், இந்த ஆர்டரின் விலையை மாற்றவோ கூடுதலாக எதுவும் வழங்கவோ முடியாது. உங்களுக்கு வசதியான நேரத்தில் மீண்டும் டெலிவரி செய்யலாம், அல்லது ஆர்டரைத் திருப்பி அனுப்பலாம். எது வேண்டும்?",
    },
    "not_understood": {
        "en": "Sorry, I didn't get that. {reask}",
        "hinglish": "Sorry, samajh nahi aaya. {reask}",
        "hi": "माफ़ कीजिए, समझ नहीं आया। {reask}",
        "ta": "மன்னிக்கவும், புரியவில்லை. {reask}",
    },
    "reminder": {
        "en": "Hi {name}, a reminder about your {brand} order ({item}). Please reply here so we can deliver it. {reask}",
        "hinglish": "Namaste {name}, aapke {brand} order ({item}) ke baare mein reminder. Delivery ke liye yahan reply kijiye. {reask}",
        "hi": "नमस्ते {name}, आपके {brand} ऑर्डर ({item}) के बारे में याद दिला रहे हैं। डिलीवरी के लिए यहाँ जवाब दीजिए। {reask}",
        "ta": "வணக்கம் {name}, உங்கள் {brand} ஆர்டர் ({item}) பற்றிய நினைவூட்டல். நாங்கள் டெலிவரி செய்ய இங்கே பதிலளிக்கவும். {reask}",
    },
    "human_handoff": {
        "en": "I'm connecting you to our support team. Someone will reply here shortly.",
        "hinglish": "Hum aapko hamari support team se jod rahe hain. Koi jaldi hi yahan reply karega.",
        "hi": "हम आपको अपनी सपोर्ट टीम से जोड़ रहे हैं। कोई जल्द ही यहाँ जवाब देगा।",
        "ta": "உங்களை எங்கள் சப்போர்ட் குழுவுடன் இணைக்கிறேன். விரைவில் இங்கே ஒருவர் பதிலளிப்பார்.",
    },
    "write_failed": {
        "en": "Sorry, I couldn't update this right now. Our support team will confirm it with you shortly.",
        "hinglish": "Sorry, abhi yeh update nahi ho paaya. Hamari support team jaldi aapse confirm karegi.",
        "hi": "माफ़ कीजिए, अभी यह अपडेट नहीं हो पाया। हमारी सपोर्ट टीम जल्द ही आपसे पुष्टि करेगी।",
        "ta": "மன்னிக்கவும், இப்போது இதைப் புதுப்பிக்க முடியவில்லை. எங்கள் சப்போர்ட் குழு விரைவில் உங்களுடன் உறுதிப்படுத்தும்.",
    },
    "already_done": {
        "en": "Your request is already recorded. If you need a change, I've passed your message to our support team.",
        "hinglish": "Aapki request pehle hi record ho chuki hai. Change ke liye aapka message hamari support team ko bhej diya gaya hai.",
        "hi": "आपका अनुरोध पहले ही दर्ज हो चुका है। बदलाव के लिए आपका संदेश हमारी सपोर्ट टीम को भेज दिया गया है।",
        "ta": "உங்கள் கோரிக்கை ஏற்கனவே பதிவு செய்யப்பட்டுள்ளது. மாற்ற வேண்டுமென்றால், உங்கள் செய்தியை எங்கள் சப்போர்ட் குழுவுக்கு அனுப்பியுள்ளேன்.",
    },
    "what_to_change": {
        "en": "No problem. Please tell me what to change.",
        "hinglish": "Koi baat nahi. Bataiye kya change karna hai.",
        "hi": "कोई बात नहीं। बताइए क्या बदलना है।",
        "ta": "சரி. என்ன மாற்ற வேண்டும் என்று சொல்லுங்கள்.",
    },
    # ---------------------------------------------------------------- "reask": repeat the open question
    "reask_slot": {
        "en": "Which day ({days}) and time (morning, afternoon or evening) works for you?",
        "hinglish": "Kaunsa din ({days}) aur time (subah, dopahar ya shaam) theek rahega?",
        "hi": "कौन सा दिन ({days}) और समय (सुबह, दोपहर या शाम) ठीक रहेगा?",
        "ta": "எந்த நாள் ({days}) மற்றும் நேரம் (காலை, மதியம் அல்லது மாலை) உங்களுக்கு வசதி?",
    },
    "reask_cod": {
        "en": "Would you like to pay online, or choose a new delivery day?",
        "hinglish": "Kya aap online pay karna chahenge, ya dobara delivery ke liye koi din batayenge?",
        "hi": "क्या आप ऑनलाइन भुगतान करना चाहेंगे, या दोबारा डिलीवरी के लिए कोई दिन बताएँगे?",
        "ta": "ஆன்லைனில் செலுத்த விரும்புகிறீர்களா, அல்லது மீண்டும் டெலிவரிக்கு ஒரு நாள் சொல்கிறீர்களா?",
    },
    "reask_refused": {
        "en": "Would you like a new delivery, or should we return the order?",
        "hinglish": "Kya aapko dobara delivery chahiye, ya hum order wapas bhej dein?",
        "hi": "क्या आप दोबारा डिलीवरी चाहते हैं, या हम ऑर्डर वापस भेज दें?",
        "ta": "மீண்டும் டெலிவரி வேண்டுமா, அல்லது ஆர்டரைத் திருப்பி அனுப்பலாமா?",
    },
}


def fmt_date(d: date, lang: str) -> str:
    """28 Dec 2026 -> 'Mon 28 Dec' (en/hinglish) or 'सोमवार 28/12' (hi) / 'திங்கள் 28/12' (ta)."""
    wd = WEEKDAYS.get(lang, WEEKDAYS["en"])[d.weekday()]
    if lang in ("hi", "ta"):
        return f"{wd} {d.day:02d}/{d.month:02d}"
    return f"{wd} {d.day} {MONTHS[d.month - 1]}"


def slot_name(slot: str, lang: str) -> str:
    return SLOT_NAMES.get(lang, SLOT_NAMES["en"]).get(slot, slot)


def render(key: str, lang: str, **params) -> str:
    """Look up the template, fall back to English if a language is missing, fill the params."""
    lang = lang if lang in LANGS else "en"
    table = T[key]
    text = table.get(lang) or table["en"]
    return text.format(**params)
