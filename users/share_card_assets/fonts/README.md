# Share card fallback fonts

`users/share_card.py` draws a profile name with Inter first. These Noto fonts
draw the characters Inter does not cover, so names in the scripts of the site's
languages get a card. They stay on the server; no page serves them.

The files are the variable fonts from
[google/fonts](https://github.com/google/fonts) at commit
`4662aa00aa3cbe69de11428b65ead922c2ab9683`, renamed without the axis suffix (for
example `ofl/notosansthai/NotoSansThai[wdth,wght].ttf` became
`NotoSansThai.ttf`). The weight is the first variation axis of every file.

| File                     | Scripts                       |
| ------------------------ | ----------------------------- |
| `NotoSansThai.ttf`       | Thai                          |
| `NotoSansLao.ttf`        | Lao                           |
| `NotoSansKhmer.ttf`      | Khmer                         |
| `NotoSansMyanmar.ttf`    | Myanmar (Burmese, Karen)      |
| `NotoSansDevanagari.ttf` | Devanagari (Hindi, Marathi, Nepali) |
| `NotoSansBengali.ttf`    | Bengali                       |
| `NotoSansGurmukhi.ttf`   | Gurmukhi (Punjabi)            |
| `NotoSansGujarati.ttf`   | Gujarati                      |
| `NotoSansTamil.ttf`      | Tamil                         |
| `NotoSansTelugu.ttf`     | Telugu                        |
| `NotoSansKannada.ttf`    | Kannada                       |
| `NotoSansMalayalam.ttf`  | Malayalam                     |
| `NotoSansSinhala.ttf`    | Sinhala                       |
| `NotoSerifTibetan.ttf`   | Tibetan (Tibetan, Dzongkha). Noto has no maintained sans Tibetan. |
| `NotoSansArabic.ttf`     | Arabic (Arabic, Urdu, Pashto) |
| `NotoSansThaana.ttf`     | Thaana (Dhivehi)              |
| `NotoSansSC.ttf`         | Han, kana                     |
| `NotoSansKR.ttf`         | Hangul                        |

All of them use the SIL Open Font License 1.1. `OFL.txt` lists the copyright
notice of each family and the license text.
