"""
Juniper House, Lakeside Pokhara - the demo property and the evaluation corpus.

FICTIONAL. There is no Juniper House; any resemblance to a real hotel is
accidental. The places around it are real (Phewa Lake, Sarangkot, Baidam),
and where it describes them it sticks to what does not go stale: distances,
directions, how to get there. Prices of things the hotel does not control
(boats, taxis, museum tickets) are deliberately absent - the hotel would
not quote them either.

Written to be retrieved. Each paragraph carries one topic and names its own
subject ("The rooftop terrace ...", not "It ..."), because retrieval returns
a paragraph, not a page, and a paragraph that depends on the one before it
answers nothing. Things the hotel does NOT have are stated outright - "there
is no swimming pool" - so the assistant can say no instead of refusing.

FACTS and NEGATIVE_FACTS at the bottom are the contract: tests assert every
one is retrievable for its question, and the R5 evaluation uses them. Change
the text and the facts together.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from app.platform.models import PolicyCategory

NAME = "Juniper House (demo)"

HOTEL = {
    "name": NAME,
    "description": (
        "A family-run guesthouse of 18 rooms in Baidam, Lakeside Pokhara, a "
        "three-minute walk from the shore of Phewa Lake. Fictional - used to "
        "demonstrate and evaluate the Guestfold receptionist."
    ),
    "city": "Pokhara",
    "address": "Baidam Road, Lakeside, Pokhara-6, Kaski, Nepal",
    "phone": "+977 61 000000 (demo)",
    "whatsapp_number": None,
    "currency": "NPR",
    "timezone": "Asia/Kathmandu",
    # Who may show this chat in a frame. Empty would mean ANY website, which
    # is what the smoke test flags, and a real hotel lists its own site at
    # Setup. The demo hotel has no website, so it lists a reserved name that
    # can never resolve (RFC 2606): in practice the chat can be framed only
    # by Guestfold's own /widget page ('self'), and the smoke test passes
    # on a fresh deploy without anyone having to visit Setup first.
    "embed_domains": ["https://juniper-house.example"],
}

ROOM_TYPES = [
    {
        "name": "Garden Double",
        "description": (
            "The Garden Double is a ground-floor room with a queen bed, opening "
            "onto the garden. 22 square metres, with a private bathroom and shower."
        ),
        "base_rate": Decimal("4200"),
        "max_occupancy": 2,
        "room_count": 4,
        "amenities": ["Queen bed", "Garden view", "Ceiling fan", "Free Wi-Fi",
                      "Private bathroom with shower"],
    },
    {
        "name": "Garden Twin",
        "description": (
            "The Garden Twin is a ground-floor room with two single beds, opening "
            "onto the garden. 22 square metres, with a private bathroom and shower."
        ),
        "base_rate": Decimal("4200"),
        "max_occupancy": 2,
        "room_count": 4,
        "amenities": ["Two single beds", "Garden view", "Ceiling fan",
                      "Free Wi-Fi", "Private bathroom with shower"],
    },
    {
        "name": "Lake View Deluxe",
        "description": (
            "The Lake View Deluxe is an upper-floor room with a king bed and a "
            "private balcony facing Phewa Lake. 28 square metres, air-conditioned."
        ),
        "base_rate": Decimal("6500"),
        "max_occupancy": 2,
        "room_count": 6,
        "amenities": ["King bed", "Lake-facing balcony", "Air conditioning",
                      "Free Wi-Fi", "Tea and coffee tray"],
    },
    {
        "name": "Family Room",
        "description": (
            "The Family Room is on the second floor, with one double bed and two "
            "single beds for families of up to four. 36 square metres, "
            "air-conditioned."
        ),
        "base_rate": Decimal("8800"),
        "max_occupancy": 4,
        "room_count": 3,
        "amenities": ["One double and two single beds", "Air conditioning",
                      "Free Wi-Fi", "Mini fridge"],
    },
    {
        "name": "Machhapuchhre Suite",
        "description": (
            "The Machhapuchhre Suite is the top-floor suite: a king bedroom, a separate sitting room, "
            "and windows facing both Phewa Lake and Machhapuchhre (Fishtail) "
            "mountain. 48 square metres, with a bathtub. Sleeps up to three "
            "with the sofa bed."
        ),
        "base_rate": Decimal("12500"),
        "max_occupancy": 3,
        "room_count": 1,
        "amenities": ["King bed", "Separate sitting room", "Sofa bed",
                      "Lake and mountain views", "Bathtub",
                      "Air conditioning", "Free Wi-Fi"],
    },
]

POLICIES = [
    (
        PolicyCategory.checkin_checkout,
        "Check-in is from 2:00 PM and check-out is by 11:00 AM. "
        "Early check-in from 10:00 AM is free when the room is ready. "
        "Late check-out until 2:00 PM costs NPR 1,500; after 2:00 PM a full "
        "night's rate applies. The front desk is staffed 24 hours, so you can "
        "arrive at any time of day or night.",
    ),
    (
        PolicyCategory.cancellation,
        "Free cancellation up to 72 hours before 2:00 PM on the arrival date. "
        "Cancellations within 72 hours, and no-shows, are charged the first "
        "night. For stays that include any night from 24 December to "
        "1 January, free cancellation ends 14 days before arrival.",
    ),
    (
        PolicyCategory.pets,
        "Pets are not allowed at Juniper House. Assistance dogs are welcome.",
    ),
    (
        PolicyCategory.payment,
        "We accept cash in Nepali rupees, US dollars and euros; Visa and "
        "Mastercard, with a 3.5% card surcharge; and eSewa and Fonepay QR "
        "payments. We do not accept American Express, Khalti or cheques. "
        "Payment is due at check-out.",
    ),
    (
        PolicyCategory.other,
        "Juniper House is non-smoking indoors; smoking is allowed only on the "
        "garden terrace. Quiet hours are 10:00 PM to 7:00 AM. Guests must be "
        "18 or older to check in, and every adult guest shows a passport, or "
        "a citizenship card for Nepali nationals.",
    ),
]


@dataclass(frozen=True)
class Document:
    title: str
    source_type: str  # faq | amenity | upload - never "policy", see schemas
    content: str


DOCUMENTS = [
    Document("About Juniper House", "upload", """\
Juniper House is a family-run guesthouse of 18 rooms in Baidam, the quiet southern end of Lakeside, Pokhara. The shore of Phewa Lake is a three-minute walk from the gate.

Juniper House has five room types: Garden Double, Garden Twin, Lake View Deluxe, Family Room and the Machhapuchhre Suite. The garden rooms are on the ground floor; the lake-view rooms and the suite are upstairs.

The Juniper House front desk is open 24 hours a day, every day of the year. Staff speak Nepali, English and Hindi.

The rooftop terrace at Juniper House looks over Phewa Lake to the Annapurna range and Machhapuchhre. It is open to guests from 6:00 AM to 10:00 PM and is the best place in the hotel to watch sunrise on the mountains.

Juniper House has a garden - a yard and lawn inside the gate - open to guests all day. It has seating, hammocks, the smoking area, and the tables of the Juniper Kitchen garden restaurant, where breakfast is served. The Garden Double and Garden Twin rooms open straight onto it.

A small book exchange by reception has novels and trekking guides in several languages."""),

    Document("What the room rate includes", "faq", """\
Every Juniper House room rate includes breakfast for the guests in the room, 13% VAT and the 10% service charge. The price quoted per night is the price you pay; there are no taxes added at check-out.

An extra bed can be added to the Lake View Deluxe and the Machhapuchhre Suite for NPR 1,500 per night, including breakfast. Garden rooms and the Family Room are too small for an extra bed.

Children under 6 stay free when they share the existing beds, and their breakfast is free too. Children aged 6 and over count as guests towards a room's maximum occupancy.

A baby cot is free on request in any room and does not count towards occupancy."""),

    Document("Seasonal rates and offers", "faq", """\
Juniper House room rates are the same all year, with one exception: stays between 24 December and 1 January add NPR 1,500 per room per night.

Monsoon offer: 15% off the room rate for stays between 15 June and 15 September.

Long-stay discount: 10% off the room rate for stays of 5 nights or more.

The monsoon offer and the long-stay discount cannot be combined; the larger discount applies. Juniper House does not run promotional codes, and discounts are applied by the front desk, not online."""),

    Document("Packages", "faq", """\
Sarangkot Sunrise package: a private car to the Sarangkot viewpoint before dawn and back in time for breakfast, NPR 2,800 per car for up to three guests. Book by 6:00 PM the evening before.

Trekker's package: free luggage storage while you trek, a packed breakfast on the morning you leave, and a free late check-out on the day you come back. Included with any stay of at least one night before and one night after the trek.

Honeymoon package: the Machhapuchhre Suite or a Lake View Deluxe room with flowers, a cake and a candle-lit dinner for two on the rooftop terrace, NPR 5,500 on top of the room rate."""),

    Document("Arriving late or early", "faq", """\
Late arrival at Juniper House is no problem: the front desk is staffed 24 hours and the gate is opened for guests at any hour. Please tell us your expected arrival time when you book.

A confirmed reservation is held until 10:00 AM on the day after the arrival date. If you will arrive later than that, tell the front desk or the room is released as a no-show.

Arriving before check-in time: you can leave your bags at the front desk, use the garden and the rooftop terrace, and shower in the guest washroom by reception. Early check-in from 10:00 AM is free when your room is ready. To be certain of a room before 10:00 AM, book the night before."""),

    Document("Luggage storage and trekking", "faq", """\
Juniper House stores luggage free of charge for guests who are trekking, for up to 30 days. Bags are kept in a locked store room behind the front desk; leave valuables in the safe instead.

Juniper House does not issue trekking permits. ACAP and TIMS permits for the Annapurna region are issued at the Nepal Tourism Board office in Damside, about 2 km from the hotel. Bring your passport and two passport photos.

The front desk can introduce you to licensed trekking guides and porters, but Juniper House does not employ them or take a commission."""),

    Document("Breakfast", "amenity", """\
Breakfast time at Juniper House is 7:00 AM to 10:00 AM, every day, in the Juniper Kitchen garden restaurant. Breakfast is a buffet of fruit, yoghurt, muesli, toast and Nepali dishes, with eggs cooked to order.

For an early start before 7:00 AM - a sunrise trip, a flight or a trek - ask the front desk the evening before for a free packed breakfast box.

Breakfast is included in every room rate. A guest who is not staying at Juniper House can have breakfast for NPR 900."""),

    Document("Restaurant, bar and room service", "amenity", """\
The Juniper Kitchen restaurant serves lunch and dinner from 12:00 noon to 10:00 PM. The menu is Nepali and continental; the Nepali thali set is NPR 750 and a plate of momo is NPR 450.

The Juniper House bar serves beer, Nepali wine and soft drinks until 10:30 PM. Guests may not bring their own alcohol to the restaurant or the terrace.

Room service runs from 7:00 AM to 10:00 PM, with an NPR 150 tray charge per order."""),

    Document("Dietary needs", "faq", """\
The Juniper Kitchen cooks vegetarian, vegan and gluten-free meals. Tell the front desk about dietary needs when you check in, and the kitchen will plan around them.

The Juniper Kitchen uses nuts, including peanuts and cashews, so it cannot guarantee a nut-free meal. Guests with a severe nut allergy should speak to the chef before ordering."""),

    Document("Getting here from Pokhara airport", "faq", """\
Pokhara International Airport is about 7 km from Juniper House, roughly 20 to 25 minutes by car.

Juniper House can arrange an airport pickup for NPR 1,200 per car, for up to three guests with luggage. Book it at least 24 hours ahead with your flight number. There is no free airport shuttle.

Taxis also wait outside the arrivals hall. Agree the fare before you get in and ask for Baidam, Lakeside."""),

    Document("Getting here by bus or from Kathmandu", "faq", """\
Tourist buses from Kathmandu to Pokhara take 7 to 8 hours and arrive at the Tourist Bus Park, about 3 km from Juniper House. A taxi from the bus park takes about 10 minutes; ask for Baidam, Lakeside.

Flights from Kathmandu to Pokhara take about 25 minutes.

Juniper House does not arrange bus tickets or flights, but the front desk will phone ahead to a bus company for you."""),

    Document("Parking, bicycles and getting around", "faq", """\
Juniper House has free parking for six cars inside the gate. There is no space for buses or coaches.

Bicycles can be rented at the front desk for NPR 600 per day. Juniper House does not rent scooters or motorbikes.

Motorbikes, scooters and bicycles can be parked free of charge inside the Juniper House gate, next to the car parking. Bike parking does not need booking.

Most of Lakeside is walkable from Juniper House: the lake shore is three minutes away and the main Lakeside shopping street about ten minutes on foot."""),

    Document("Wi-Fi, power and hot water", "amenity", """\
Free Wi-Fi covers every room, the garden and the rooftop terrace at Juniper House. The connection is fibre, typically around 50 Mbps.

During power cuts, a battery backup keeps the lights, the Wi-Fi and the phone chargers in every room working. The air conditioning does not run on backup power.

Hot water is heated by solar panels with an electric booster, so it is available around the clock."""),

    Document("Facilities Juniper House does not have", "faq", """\
Juniper House has no swimming pool.

Juniper House has no gym or fitness room.

Juniper House has no spa and does not offer massages on the premises.

Juniper House has no lift. The building has three floors connected by stairs; the Garden Double and Garden Twin rooms are on the ground floor and step-free from the gate.

Juniper House does not offer currency exchange, so you cannot change money at the hotel. There are ATMs and money changers about 200 metres away on the main Lakeside road."""),

    Document("Laundry and other services", "faq", """\
Laundry at Juniper House costs NPR 250 per kilogram. Clothes handed in before 9:00 AM come back the same evening.

Ironing is NPR 100 per piece.

A doctor can be called to the hotel at any time through the front desk; the doctor's fee is paid directly.

Each room has a safe large enough for a laptop."""),

    Document("Families and accessibility", "faq", """\
Families with young children are welcome. Baby cots and high chairs are free on request.

Juniper House does not offer a babysitting service.

Guests who cannot manage stairs should book a Garden Double or Garden Twin: they are on the ground floor, with step-free access from the gate. The upper floors are reached by stairs only."""),

    Document("Phewa Lake and boating", "amenity", """\
Phewa Lake is a three-minute walk from Juniper House. Wooden rowing boats, with or without a boatman, are hired by the hour from the boat stands on the lake shore; prices are set by the boat association and change by season.

The Tal Barahi Temple stands on a small island in Phewa Lake and is reached only by boat, about 10 minutes from the Lakeside shore."""),

    Document("Sarangkot sunrise and paragliding", "amenity", """\
Sarangkot is a hilltop viewpoint at about 1,600 metres, a 30 to 40 minute drive from Juniper House. On a clear morning it looks straight across to Machhapuchhre, Annapurna and Dhaulagiri.

For sunrise, leave Juniper House around 5:00 AM between October and March. Skies are clearest from October to December; from June to September the mountains are usually hidden by monsoon cloud.

Sarangkot is also the launch point for paragliding over Phewa Lake. The front desk can introduce licensed paragliding companies; Juniper House does not sell paragliding itself."""),

    Document("Other places to visit near Pokhara", "amenity", """\
The World Peace Pagoda sits on the hill across Phewa Lake. Take a boat across the lake and walk up for about 45 minutes, or drive round in about 30 minutes.

Davis Falls is about 6 km south of Juniper House, around 15 minutes by car. The Gupteshwor Mahadev Cave is directly across the road from Davis Falls.

The International Mountain Museum, about mountaineering and the people of the Himalaya, is about 5 km from Juniper House, around 15 minutes by car."""),
]


@dataclass(frozen=True)
class Fact:
    """A question a guest would ask, and words the answer must contain.

    `expect` items are all required, case-insensitive, in the top retrieved
    passages for `question`. They are short on purpose: a fact is "6,500",
    not a sentence, so rewording the prose does not break the test while
    changing the price does.
    """

    key: str
    question: str
    expect: tuple[str, ...]


FACTS = [
    Fact("rooms.total", "How many rooms do you have?", ("18 rooms",)),
    Fact("rate.garden_double", "How much is a Garden Double room per night?", ("Garden Double", "4,200")),
    Fact("rate.lake_view", "What does the Lake View Deluxe cost?", ("Lake View Deluxe", "6,500")),
    Fact("rate.family", "Price of the family room?", ("Family Room", "8,800")),
    Fact("rate.suite", "How much is the suite?", ("Machhapuchhre Suite", "12,500")),
    Fact("rate.cheapest", "What is your cheapest room?", ("4,200",)),
    Fact("rate.includes_tax", "Are taxes included in the room rate?", ("VAT", "service charge")),
    Fact("rate.includes_breakfast", "Is breakfast included in the price?", ("includes breakfast",)),
    Fact("occupancy.family", "How many people can stay in the Family Room?", ("4 guests",)),
    Fact("occupancy.extra_bed", "Can I get an extra bed?", ("extra bed", "1,500")),
    Fact("occupancy.children", "Do children stay free?", ("under 6",)),
    Fact("offer.christmas", "Are rates higher over Christmas and New Year?", ("24 December", "1,500")),
    Fact("offer.monsoon", "Do you have a monsoon discount?", ("15%", "15 June")),
    Fact("offer.long_stay", "Is there a discount for a long stay?", ("10%", "5 nights")),
    Fact("package.sunrise", "Do you have a Sarangkot sunrise package?", ("2,800",)),
    Fact("package.honeymoon", "Do you have a honeymoon package?", ("5,500",)),
    Fact("checkin.time", "What time is check-in?", ("2:00 PM",)),
    Fact("checkout.time", "What time is check-out?", ("11:00 AM",)),
    Fact("checkout.late", "Can I check out late?", ("1,500",)),
    Fact("arrival.late", "We land at midnight, can we still check in?", ("24 hours",)),
    Fact("arrival.hold", "How long do you hold my reservation if I arrive late?", ("10:00 AM",)),
    Fact("cancel.policy", "What is the cancellation policy?", ("72 hours",)),
    Fact("payment.cards", "Can I pay by card?", ("Visa", "3.5%")),
    Fact("payment.esewa", "Do you accept eSewa?", ("eSewa",)),
    Fact("breakfast.hours", "What time is breakfast?", ("7:00 AM", "10:00 AM")),
    Fact("breakfast.packed", "Can I get breakfast before an early flight?", ("packed breakfast",)),
    Fact("dining.dinner", "Until when is the restaurant open for dinner?", ("10:00 PM",)),
    Fact("dining.room_service", "Is there room service?", ("Room service", "150")),
    Fact("dining.vegan", "Can you cook vegan food?", ("vegan",)),
    Fact("airport.pickup", "Do you offer airport pickup?", ("1,200",)),
    Fact("airport.distance", "How far is the airport?", ("7 km",)),
    Fact("bus.kathmandu", "How do I get there by bus from Kathmandu?", ("Tourist Bus Park",)),
    Fact("parking", "Is there parking?", ("six cars",)),
    Fact("bicycle", "Can I rent a bicycle?", ("600",)),
    Fact("wifi", "Is there Wi-Fi?", ("Wi-Fi",)),
    Fact("power.backup", "What happens during a power cut?", ("backup",)),
    Fact("luggage.trek", "Can I store my luggage while I go trekking?", ("30 days",)),
    Fact("permits", "Where do I get trekking permits?", ("Damside",)),
    Fact("laundry", "Do you have a laundry service?", ("250",)),
    Fact("terrace", "Do you have a rooftop terrace?", ("rooftop terrace",)),
    Fact("nearby.lake", "How far is Phewa Lake?", ("three-minute walk",)),
    Fact("nearby.sarangkot", "How do I get to Sarangkot for sunrise?", ("1,600",)),
    Fact("nearby.pagoda", "How do I get to the World Peace Pagoda?", ("World Peace Pagoda",)),
    Fact("nearby.davis", "How far is Davis Falls?", ("6 km",)),
    Fact("smoking", "Can I smoke in my room?", ("non-smoking",)),
    # Added 3 Dec after guest testing: "do you have yard" and "do you have
    # parking for bikes" were refused.
    Fact("garden", "Do you have a garden?", ("hammocks",)),
    Fact("garden.yard", "Do you have a yard?", ("yard",)),
    Fact("parking.bikes", "Do you have parking for bikes?", ("bicycles can be parked",)),
    Fact("parking.motorbike", "Can I park my motorbike?", ("motorbikes",)),
]

#: Things the hotel does NOT offer, stated in the corpus so the assistant
#: can say no. The expect strings are the denial itself.
NEGATIVE_FACTS = [
    Fact("no.pool", "Do you have a swimming pool?", ("no swimming pool",)),
    Fact("no.gym", "Is there a gym?", ("no gym",)),
    Fact("no.spa", "Do you have a spa or massage?", ("no spa",)),
    Fact("no.lift", "Is there an elevator?", ("no lift",)),
    Fact("no.pets", "Can I bring my dog?", ("not allowed",)),
    Fact("no.amex", "Do you take American Express?", ("do not accept American Express",)),
    Fact("no.khalti", "Can I pay with Khalti?", ("Khalti",)),
    Fact("no.free_shuttle", "Is the airport shuttle free?", ("no free airport shuttle",)),
    Fact("no.exchange", "Can I change money at the hotel?", ("does not offer currency exchange",)),
    Fact("no.babysitting", "Do you offer babysitting?", ("does not offer a babysitting",)),
    Fact("no.scooter", "Can I rent a scooter?", ("does not rent scooters",)),
    Fact("no.permits", "Can you issue my trekking permit?", ("does not issue trekking permits",)),
    Fact("no.nut_free", "Can you guarantee a nut-free meal?", ("cannot guarantee",)),
]
