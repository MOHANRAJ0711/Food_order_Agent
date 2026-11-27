"""Salem hotel service-area data (Salem City + Salem District, Tamil Nadu).

Sources:
- PIN codes, towns and taluks: the table supplied by the restaurant owner. Only those PINs are used: the agent
  never guesses or derives a PIN (a 636 prefix does not mean Salem).
- Villages: the Salem District panchayat list supplied by the owner (385 villages, 20 blocks). The first block in
  that list had no heading; from its villages (Thalaivasal, Aragalur, Navalur...) it is Thalaivasal block.
- Coordinates are approximate (marked approx=True) and only used for the delivery radius / travel time.
  Admins can correct them with PATCH /api/admin/localities/{id}.
"""
from __future__ import annotations

DISTRICT = "Salem"
STATE = "Tamil Nadu"
KITCHEN = ("Spice Route - Five Roads", "Salem", "Omalur Main Road, Five Roads, Salem", 11.6643, 78.1460)

# Salem city PIN codes (owner's table). PIN -> localities served.
CITY_PINCODES = {
    "636001": ["Salem", "Collectorate", "Thillainagar"],
    "636002": ["Shevapet"],
    "636003": ["Ammapettai"],
    "636004": ["Alagapuram"],
    "636005": ["Suramangalam"],
    "636006": ["Gugai", "Dadagapatti"],
    "636007": ["Hasthampatti", "Peramanur"],
    "636008": ["Kannankurichi", "Gorimedu"],
    "636009": ["Arisipalayam", "Leigh Bazaar"],
    "636010": ["Kondalampatti", "Nattamangalam"],
    "636011": ["Periyar University", "Saminaickenpatti"],
    "636012": ["Karuppur", "Vattakadu"],
    "636013": ["Salem Steel Plant"],
    "636016": ["Fairlands"],
    "636017": ["Allikuttai"],
}

# Salem city localities: name, aliases, PIN (owner's table, or None), taluk, lat, lng (approximate).
CITY_LOCALITIES = [
    ("Collectorate", "salem collectorate, collector office", "636001", "Salem", 11.6598, 78.1556),
    ("Thillainagar", "thillai nagar", "636001", "Salem", 11.6625, 78.1510),
    ("Shevapet", "sevvaipettai, sevapet", "636002", "Salem", 11.6555, 78.1600),
    ("Ammapettai", "ammapet, ammapettai", "636003", "Salem", 11.6510, 78.1800),
    ("Alagapuram", "azhagapuram", "636004", "Salem", 11.6790, 78.1430),
    ("Five Roads", "5 roads, five road", None, "Salem", 11.6643, 78.1460),
    ("Suramangalam", "suramangalam", "636005", "Salem West", 11.6720, 78.1170),
    ("Gugai", "guhai", "636006", "Salem South", 11.6400, 78.1650),
    ("Dadagapatti", "dadagapatty", "636006", "Salem South", 11.6350, 78.1700),
    ("Hasthampatti", "hastampatti, hasthampatty", "636007", "Salem", 11.6700, 78.1600),
    ("Peramanur", "", "636007", "Salem", 11.6680, 78.1500),
    ("Kannankurichi", "kannankurichi", "636008", "Salem", 11.6960, 78.1700),
    ("Gorimedu", "", "636008", "Salem", 11.6850, 78.1650),
    ("Arisipalayam", "", "636009", "Salem", 11.6470, 78.1470),
    ("Leigh Bazaar", "leigh bazar, lee bazaar", "636009", "Salem", 11.6500, 78.1520),
    ("Kondalampatti", "kondalampatty", "636010", "Salem South", 11.6230, 78.1250),
    ("Nattamangalam", "", "636010", "Salem South", 11.6150, 78.1300),
    ("Saminaickenpatti", "saminaickenpatty", "636011", "Salem", 11.7180, 78.0790),
    ("Karuppur", "", "636012", "Omalur", 11.7310, 78.0900),
    ("Vattakadu", "", "636012", "Omalur", 11.7350, 78.0850),
    ("Salem Steel Plant", "steel plant, sail steel plant", "636013", "Omalur", 11.7150, 78.0300),
    ("Fairlands", "fair lands", "636016", "Salem", 11.6800, 78.1350),
    ("Allikuttai", "alikuttai", "636017", "Salem", 11.6280, 78.1880),
    ("Meyyanur", "meyyanoor", None, "Salem", 11.6610, 78.1400),
    ("Swarnapuri", "swarnapuri", None, "Salem", 11.6750, 78.1400),
    ("Asthampatti", "asthampatty", None, "Salem", 11.6660, 78.1620),
    ("Seelanaickenpatti", "seelanaickenpatty", None, "Salem South", 11.6300, 78.1800),
    ("Jagir Ammapalayam", "jagir ammapalayam", None, "Salem West", 11.6800, 78.1050),
]

# Towns: name, aliases, PIN (owner's table, or None = ask the caller), taluk, lat, lng (approximate).
TOWNS = [
    ("Ayothiapattinam", "ayothiyapattinam, ayodhiyapattinam", "636103", "Salem", 11.6760, 78.2380),
    ("Attur", "aathur", "636102", "Attur", 11.5940, 78.6010),
    ("Aragalur", "", "636101", "Pethanaickenpalayam", 11.5500, 78.6900),
    ("Yercaud", "", "636601", "Yercaud", 11.7753, 78.2093),
    ("Mettur", "mettur dam town", "636401", "Mettur", 11.7865, 77.8007),
    ("Omalur", "", "636455", "Omalur", 11.7440, 78.0450),
    ("Sankari", "sankagiri, sankari", "637301", "Sankari", 11.4740, 77.8690),
    ("Edappadi", "edapadi", "637101", "Edappadi", 11.5830, 77.8390),
    ("Vazhapadi", "valapady, vazhapady, valappadi", "636115", "Vazhapadi", 11.6560, 78.4020),
    ("Gangavalli", "", "636105", "Gangavalli", 11.4980, 78.6480),
    ("Thalaivasal", "talaivasal", "636112", "Attur", 11.5830, 78.7560),
    ("Elampillai", "ilampillai", "637502", "Sankari", 11.6110, 78.0060),
    ("Kolathur", "kolathoor", "636303", "Mettur", 11.8560, 77.7440),
    ("Kamalapuram", "", "636309", "Omalur", 11.7800, 78.0650),
    ("Danishpet", "dhanishpet", "636354", "Omalur", 11.8820, 78.0900),
    ("Pethanaickenpalayam", "pethanaickenpalayam, p n palayam", "636109", "Pethanaickenpalayam", 11.5560, 78.5400),
    # In the owner's taluk table but without a PIN: the agent must ask for it.
    ("Panamarathupatti", "panamarathupatty", None, "Salem", 11.5650, 78.2150),
    ("Thammampatti", "thammampatty", None, "Gangavalli", 11.4430, 78.4840),
    ("Mecheri", "", None, "Mettur", 11.7800, 77.9250),
    ("Tharamangalam", "taramangalam", None, "Omalur", 11.6960, 77.9730),
    ("Thevoor", "thevur", None, "Sankari", 11.5400, 77.7600),
    ("Poolampatti", "", None, "Edappadi", 11.5600, 77.7650),
    ("Belur", "", None, "Vazhapadi", 11.7100, 78.4100),
    ("Manjakuttai", "", None, "Yercaud", 11.8200, 78.2700),
    ("Kanavaipudur", "kanavaipudhur", None, "Kadayampatti", 11.8400, 78.0200),
    ("Kadayampatti", "", None, "Kadayampatti", 11.8600, 78.0700),
    # Other district towns named in the specification (PIN unknown: ask).
    ("Mallur", "", None, "Salem", 11.5480, 78.1420),
    ("Nangavalli", "", None, "Mettur", 11.7630, 77.8850),
    ("Konganapuram", "", None, "Edappadi", 11.5500, 77.9200),
    ("Veerapandi", "", None, "Salem", 11.5870, 78.0900),
]

# Landmarks: name, aliases, the locality/town it stands in, verified (False = mapping not yet confirmed by
# the owner). Landmarks are address references only: the agent still asks for house number and street.
LANDMARKS = [
    ("Periyar University", "periyar univ, periyar university salem", "Saminaickenpatti", True),
    ("Salem Steel Plant", "steel plant", "Salem Steel Plant", True),
    ("Sona College of Technology", "sona college, sona tech", "Suramangalam", False),
    ("AVS College of Technology", "avs college, a v s college", "Ayothiapattinam", False),
    ("Government Arts College Salem", "government arts college, govt arts college, arts college", "Hasthampatti", False),
    ("Vinayaka Missions", "vinayaka mission, vinayaka missions university", "Veerapandi", False),
    ("Government Mohan Kumaramangalam Medical College", "gmkmc, mohan kumaramangalam medical college, "
     "government medical college, salem government hospital, gh", "Collectorate", False),
    ("Thiagarajar Polytechnic College", "thiagarajar polytechnic, thiyagarajar polytechnic", "Suramangalam", False),
    ("Salem New Bus Stand", "new bus stand, puthiya bus stand", "Meyyanur", False),
    ("Salem Old Bus Stand", "old bus stand, town bus stand, pazhaya bus stand", "Shevapet", False),
    ("Salem Junction Railway Station", "salem junction, railway station, salem jn", "Suramangalam", False),
    ("Kurumbapatti Zoological Park", "kurumbapatti zoo, kurumbapatti park, salem zoo", "Kannankurichi", False),
    ("Yercaud Lake", "yercaud boat house", "Yercaud", True),
    ("Mettur Dam", "stanley reservoir", "Mettur", True),
]

# Block -> the block headquarters town the agent can suggest when asking for the nearest town.
BLOCK_TOWNS = {
    "Thalaivasal": "Thalaivasal", "Attur": "Attur", "Gangavalli": "Gangavalli",
    "Pethanaickenpalayam": "Pethanaickenpalayam", "Valapady": "Vazhapadi", "Ayothiyapattinam": "Ayothiapattinam",
    "Yercaud": "Yercaud", "Salem": "Salem", "Panamarathupatti": "Panamarathupatti", "Veerapandi": "Veerapandi",
    "Magudanchavadi": "Edappadi", "Sankari": "Sankari", "Konganapuram": "Konganapuram", "Edappadi": "Edappadi",
    "Kolathur": "Kolathur", "Mecheri": "Mecheri", "Nangavalli": "Nangavalli", "Tharamangalam": "Tharamangalam",
    "Omalur": "Omalur", "Kadayampatti": "Kadayampatti",
}

# Salem District villages by block (owner's panchayat list, 385 villages).
VILLAGES = {
    "Thalaivasal": [
        "Aragalur", "Arathi Agraharam", "Deviyakurichi", "East Rajapalayam", "Govindampalayam", "Iluppanatham",
        "Kamakkapalayam", "Kattukottai", "Kavarpanai", "Ladduvadi", "Manivilundan", "Navakurichi", "Navalur",
        "Pagadapady", "Pattuthurai", "Periyeri", "Puliankurichi", "Punavasal", "Puthur", "Sadasivapuram", "Sarvoy",
        "Sarvoy Pudur", "Sathappady", "Siruvachur", "Sitheri", "Thalaivasal", "Thenkumarai", "Thittacheri",
        "Thiyaganur", "Unathur", "Vadakumarai", "Varagur", "Vellaiyur", "Veppampoondi", "Veppanatham",
    ],
    "Attur": [
        "Akkichettipalayam", "Ammampalayam", "Appamasamudram Salem", "Arasanatham", "Chokkanathapuram",
        "Eachampatty", "Kallanatham", "Kalpaganur", "Koolamedu", "Kothampadi", "Malliakarai", "Manjini", "Paithur",
        "Pungavadi", "Ramanaickenpalayam", "Seeliampatty", "Thandavarayapuram", "Thennakudipalayam", "Thulukanur",
        "Valaiyamadevi",
    ],
    "Gangavalli": [
        "Anaiyampatti", "Belur", "Goodamalai", "Jangamasamudram", "Kadambur", "Kondayampalli", "Krishnapuram",
        "Manmalai", "Naduvalur", "Nagiyampatti", "Odhiyathur", "Pachamalai", "Thagarapudur", "Ulipuram",
    ],
    "Pethanaickenpalayam": [
        "A.Karadipatti", "A.Komarapalayam", "Ariyapalayam", "B.Karadipatti", "C.Kalrayan Therkku Nadu",
        "C.Kalrayan Vadakku Nadu", "Chinnakrishnapuram", "Dhalavaipatti", "Edayapatti", "Gopalapuram", "Kalarampatti",
        "Kalleiripatti", "Kalyanaigiri", "Kottavadi", "M.Udayampalayam", "Muthagoundanoor", "Oddapatti", "Olappadi",
        "P.Kalrayan Hills Keelnadu", "P.Kalrayan Hills Melnadu", "Palaniyapuri", "Panamadal", "Pappinaickenpatti",
        "Periyakrishnapuram", "Puthiragoundampalayam", "Sekkadipatti", "Thamayanur", "Thandanur", "Thennampillaiyur",
        "Thumbal", "Umayalpuram", "Vadugathampatti", "Vaithigoundanpudur", "Veeragoundanoor", "Vellalapatti",
        "West Rajapalayam",
    ],
    "Valapady": [
        "Athanurpatti", "Chandrapillaivalasu", "Chinnamanaickenpalayam", "Kattuveppilaipatti", "Kolathukombai",
        "Komarapalayam", "Kurichi", "Mannaickenpatti", "Mannarpalayam", "Muthampatti", "Neermullikuttai",
        "Ponnarampatti", "Puzhuthikuttai", "Singipuram", "Somampatti", "Thekkalpatti", "Thirumanur",
        "Thukkiyampalayam", "Veppilaipatti", "Vilaripalayam",
    ],
    "Ayothiyapattinam": [
        "A.N.Mangalam", "Achankuttapatty", "Adhikaripatti", "Aladipatti", "Anupur", "Chinnagoundapuram", "Chinnanur",
        "D.Perumapalayam", "Dasanaickenpatti", "Karipatti", "Karumapuram", "Kootathupatti", "Korathupatti",
        "Kullampatti", "Kuppanur", "M.Palapatti", "M.Perumapalayam", "M.Thathanur", "Masinaickenpatti", "Mettupatti",
        "Minnampalli", "Pallipatti", "Periyagoundapuram", "Poovanoor", "S.N.Mangalam", "Sukkampatti", "Thailanur",
        "Udayapatti", "Valaiyakaranur", "Valasaiyur", "Veeranam", "Vellalagundam",
    ],
    "Yercaud": [
        "Manjakuttai", "Maramangalam", "Nagalur", "Semmanatham", "Thalaisolai", "Vazhavanthi", "Vellakkadai", "Velur",
        "Yercaud",
    ],
    "Salem": [
        "Andipatti", "Ayyamperumampatti", "Chettichavadi", "Dhalavaipatti", "Erumapalayam", "Inamvedugathampatti",
        "Kondappanaickenpatti", "Majaragollapatti", "Mallamoopampatti", "Sanyasigundu", "Sarkargollapatti",
        "Selathampatti", "Thirumalaigiri", "Vattamuthampatti",
    ],
    "Panamarathupatti": [
        "Amani Kondalampatti", "Ammapalayam", "Dasanaickenpatti", "Ervadivaniyampadi", "Gajjalnaickenpatti",
        "Kammalapatti", "Kuralnatham", "Mookkuthipalayam", "Nazhikkalpatti", "Neikkarapatty", "Nilavarapatti",
        "Pallitherupatti", "Parapatti", "Peramanur", "Santhiyur", "Santhiyur Attayampatty", "Thammanaickenpatty",
        "Thippampatty", "Thumbalpatti", "Vazhakkuttapatti",
    ],
    "Veerapandi": [
        "Akkarapalayam", "Anaikuttapatti", "Ariyagoundampatti", "Chennagiri", "Ettimanickampatti", "Inambiroji",
        "Kadathur Agr.", "Kalparapatti", "Keerapappambadi", "Maramangalathupatti", "Marulayampalayam", "Mooduthurai",
        "Murungapatti", "Pappaarapatti", "Periya Seeragapadi", "Perumagoundampatti", "Perumampatti", "Poolavari",
        "Puthur Agr.", "Rajapalayam", "Rakkipatti", "Senaipalayam", "Uthamasolapuram", "Veerapandi", "Vembadithalam",
    ],
    "Magudanchavadi": [
        "A.Pudur", "Agr.Thalaiyur", "Egapuram", "Gudalur", "Kaligoundampalayam", "Kanagagiri", "Kandarkulamanickam",
        "Kannanderi", "Mac.Donald Choultry", "Naduvaneri", "Thappakuttai", "Vaikundam",
    ],
    "Sankari": [
        "Alathur", "Annathanapatti", "Chinnagoundanur", "Devannagoundanur", "Irugalur", "Iveli", "Katheri",
        "Kaveripatti", "Kaveripatti Agraharam", "Koneripatti", "Koneripatti Agrm.", "Kottavaradhampatti",
        "Morur East", "Morur West", "Mottaiyanur", "Olakkachinnanur", "Pullagoundampatti", "Pullagoundampatti Agrm.",
        "Sanyasipatti Agraharam", "Sungudivaradhampatti", "Vadugapatti", "Veerachipalayam",
    ],
    "Konganapuram": [
        "Erumaipatti", "Katchupalli", "Konasamudram", "Koranampatti", "Kurumbapatti", "Pudupalayam", "Samudram",
        "Thangayur", "Vellalapuram",
    ],
    "Edappadi": [
        "Adaiyur", "Avaniperur East", "Chettimankurichi", "Chithoor", "Dadhapuram", "Iruppali", "Nedungulam",
        "Pakkanadu", "Vellarivelli", "Vembaneri",
    ],
    "Kolathur": [
        "Alamarathupatti", "Chithiraipattipudur", "Dhinnapatti", "Kannamoochi", "Karungallur", "Kaveripuram",
        "Kolnaickenpatti", "Lakkampatti", "Moolakkadu", "Navapatti", "Palamalai", "Pannavadi", "Sampalli",
        "Singiripatti",
    ],
    "Mecheri": [
        "Amaram", "Aranganoor", "Banapuram", "Bukkampatti", "Koonandiyur", "Koppampatti", "Kuttapatti", "M.Kalipatti",
        "M.N.Patti", "Mallikundham", "Olaipatti", "Pallipatti", "Pottaneri", "Sathapadi", "Thethigiripatti", "Vellar",
        "Virudasampatti",
    ],
    "Nangavalli": [
        "Avadathur", "Chinnasoragai", "Gonur", "Karikkapatti", "Periyasoragai", "Sanarapatti", "Surapalli",
        "Thoramangalam", "Veerakkal",
    ],
    "Tharamangalam": [
        "Alagusamudram", "Amaragundhi", "Ariyampatti", "Arurpatti", "Desavilakku", "Duttampatti", "Edayapatti",
        "Elavampatti", "Karukkalvadi", "Kurukkupatti", "Mallikuttai", "Manathal", "Panikkanur", "Pappampadi",
        "Ramireddipatti", "Selavadai", "T.Konagapadi",
    ],
    "Omalur": [
        "Balbakki", "Ettikuttapatti", "Gollapatti", "Kamalapuram", "Kottagoundampatti", "Kottamariammankoil",
        "Kottamettupatti", "M.Chettipatti", "Manguppai", "Moogilpadi", "Muthunaikenpatti", "Nallagoundampatti",
        "Naranampalayam", "Pachanampatti", "Pagalpatti", "Periyeripatti", "Pottipuram", "Puliampatti",
        "S.Chettipatti", "Saminaikenpatti", "Sangeethapatti", "Sellapillaikuttai", "Semmankoodal", "Sikkampatti",
        "Sikkanampatti", "Thathiyampatti", "Thekkampatti", "Thindamangalam", "Tholasampatti", "Thumbipadi",
        "U.Maramangalam", "Vellakkalpatti", "Vellalapatti",
    ],
    "Kadayampatti": [
        "Bommiyampatti", "Danishpet", "Deevattipatti", "Dharapuram", "Gundakkal", "Kanavaipudur",
        "Kanjanaickenpatti", "Karuvalli Salem", "Kongupatti", "Kookkuttapatti", "Mookkanur", "Nadupatti",
        "Pannapatti", "Poosaripatti", "Semmandapatti", "Umblikkampatti", "Veppilai",
    ],
}


def village_count() -> int:
    return sum(len(v) for v in VILLAGES.values())
