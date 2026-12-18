"""Common given names / surnames that also appear in general word-frequency lists.

They are removed from the vocabulary allowlist so that they are always masked. This is a best-effort list; uncommon
names are already masked because they are not in the allowlist. Residual risk is documented in docs/SECURITY.md.
"""

HEBREW_NAMES = """
אברהם יצחק יעקב משה אהרן אהרון דוד שלמה יוסף בנימין שמעון לוי יהודה דן נפתלי גד אשר יששכר זבולון ראובן
שמואל אליהו אלי אליעזר אלעזר אריאל אריה אבי אביב אבנר אדם אהוד אודי אופיר אור אורי אורן אושר איתי איתן אלון
אמיר אמנון אסף ארז בועז ברק גיא גיל גלעד גל דור דורון דניאל הראל זיו חיים חן טל יאיר יגאל ידין יהונתן יואב
יובל יונתן יורם יחזקאל ירון ישי ישראל כפיר מאיר מוטי מיכאל מנחם מרדכי נדב נועם נתן ניר עדי עומר עמית עמרי עזרא
ערן פנחס צבי רון רועי רז רפאל שגיא שחר שי שלום שמעון תומר תמיר רותם נגה ליאור ליאת
שרה רבקה רחל לאה מרים חנה אסתר רות נעמי דבורה יעל אביגיל אילנה אורית אורנה איילת אלה אסנת בתיה גילה גלית דנה
דפנה הדס הילה ורד זהבה חגית חוה טליה טלי יפה יפית יעלי כרמל לימור ליה ליהי מאיה מיכל מירב מעיין נועה נורית
נטע ספיר עדן ענבל ענת עינב קרן רוני רונית רינה שולמית שירה שירן שני שקד תמר תהילה הדר אביטל מורן מור שיר
כהן לוי מזרחי פרץ ביטון דהן אברהמי פרידמן אזולאי מלכה כץ יוסף עמר אוחיון חדד גבאי שפירא בן דוד ברגר גולן
""".split()

ENGLISH_NAMES = """
john james robert michael william david richard joseph thomas charles daniel matthew anthony mark paul steven
andrew joshua kevin brian george edward ronald timothy jason jeffrey ryan jacob gary nicholas eric jonathan
stephen larry justin scott brandon benjamin samuel frank gregory raymond alexander patrick jack dennis jerry
tyler aaron adam henry nathan peter zachary kyle noah ethan jeremy christian sean austin carl harold jordan
mary patricia jennifer linda elizabeth barbara susan jessica sarah karen nancy lisa betty margaret sandra ashley
kimberly emily donna michelle dorothy carol amanda melissa deborah stephanie rebecca sharon laura cynthia
kathleen amy shirley angela helen anna brenda pamela nicole emma samantha katherine christine debra rachel
catherine carolyn janet ruth maria heather diane virginia julie joyce victoria olivia kelly christina lauren
joan evelyn judith megan cheryl andrea hannah martha jacqueline frances gloria ann teresa kathryn sara janice
jean alice madison doris abigail julia judy grace denise amber marilyn beverly danielle theresa sophia marie
moshe avraham yitzhak yaakov shlomo yosef yehuda shmuel eliyahu ariel avi amir itai itay eitan yonatan noam
omer roee roi tomer yael noa maya shira tamar michal dana hila liat orly osher oshri yehudit
cohen levi levy mizrahi peretz biton dahan friedman azoulay katz amar ohayon haddad gabay shapira golan
smith johnson williams brown jones garcia miller davis rodriguez martinez hernandez lopez gonzalez wilson
anderson taylor moore jackson martin lee thompson white harris clark lewis robinson walker young allen king
wright hill green adams baker nelson carter mitchell roberts turner phillips campbell parker evans edwards
""".split()

# Very common Hebrew words that are also names: masking them would destroy meaning. They are still masked when they
# follow a name cue ("קוראים לי חיים") or match an already-collected profile value.
AMBIGUOUS_COMMON_WORDS = frozenset(
    "שלום בן בת חיים ישראל אדם דור שני יפה אור שיר אביב ברק מלכה חן טל גל".split()
)

NAME_DENYLIST: frozenset[str] = (
    frozenset(w.lower() for w in HEBREW_NAMES + ENGLISH_NAMES) - AMBIGUOUS_COMMON_WORDS
)
