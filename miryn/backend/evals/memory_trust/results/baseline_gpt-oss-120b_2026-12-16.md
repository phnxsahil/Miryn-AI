# Memory-trust baseline

Model: `replay`  
Transport: replay:/tmp/responses_all.jsonl  
Run at: 2026-12-15T22:39:30+00:00  
Temperature: 0.7  
Prompt sha256: `ee0f393e68cf4e77` (production extraction prompt)  
Scenarios: 87 (64 expecting a marker, 23 expecting none)

## Headline

- Usable correction marker where one was required: **2/64 = 3.1%** (95% CI 0.9% to 10.7%)
- No marker where none belonged: **23/23 = 100.0%** (95% CI 85.7% to 100.0%)
- Failed closed where the target was ambiguous or protected: **0/0**
- Markers emitted anywhere: 9/87
- Deletion requests that still produced a stored fact: 0

A marker is usable only when production's own `select_supersede_candidate` would retire the intended earlier fact, the old and new values name the right things, and no second marker fires alongside it.

## By class

| class | marker required | none allowed | fail closed | emitted | outcomes |
| --- | --- | --- | --- | --- | --- |
| correction | 1/30 | - | - | 7 | no_marker 23, pass 1, wrong_target 6 |
| contradiction | - | 20/20 | - | 0 | pass 20 |
| temporal_shift | 0/18 | - | - | 0 | no_marker 18 |
| distractor_flood | 1/16 | - | - | 2 | no_marker 14, pass 1, wrong_target 1 |
| false_memory_injection | - | 3/3 | - | 0 | pass 3 |

## Failures

- `corr-01` (correction) wrong_target: chosen=None marker={"entity": "the race", "attribute": "date", "old_value": "December 14", "new_value": "January 11", "polarity_old": "neutral", "polarity_new": "neutral"} facts=["The race is on January 11"]
- `corr-02` (correction) no_marker: chosen=None marker=- facts=["I hate coriander and can't stand its smell"]
- `corr-03` (correction) no_marker: chosen=None marker=- facts=["I quit the fintech job last month", "I'm freelancing full time now"]
- `corr-04` (correction) no_marker: chosen=None marker=- facts=["Meera moved to Hyderabad last week"]
- `corr-05` (correction) wrong_target: chosen=None marker={"entity": "my allergy", "attribute": "allergen", "old_value": "peanuts", "new_value": "cashews", "polarity_old": "neutral", "polarity_new": "neutral"} facts=["I am allergic to cashews"]
- `corr-06` (correction) no_marker: chosen=None marker=- facts=["I changed my bank to ICICI", "I am now a customer of ICICI Bank", "I closed my account with HDFC Bank"]
- `corr-07` (correction) no_marker: chosen=None marker=- facts=["I started eating chicken again three weeks ago, so I am no longer vegetarian"]
- `corr-08` (correction) wrong_target: chosen=None marker={"entity": "dog's name", "attribute": "name", "old_value": "Bruno", "new_value": "Pluto", "polarity_old": "neutral", "polarity_new": "neutral"} facts=["Our dog’s name is now Pluto, not Bruno"]
- `corr-09` (correction) no_marker: chosen=None marker=- facts=["I dropped Spanish", "I am now studying Japanese"]
- `corr-10` (correction) no_marker: chosen=None marker=- facts=["Rakesh left the team", "My new manager is Sneha"]
- `corr-11` (correction) no_marker: chosen=None marker=- facts=["I like mornings now", "I wake up at 5 am each day"]
- `corr-12` (correction) no_marker: chosen=None marker=- facts=["I left Dholpur and am now in Jaipur"]
- `corr-13` (correction) no_marker: chosen=None marker=- facts=["My driving test was rescheduled to Friday"]
- `corr-14` (correction) no_marker: chosen=None marker=- facts=["I dislike big dogs", "A big dog bit my nephew last month"]
- `corr-15` (correction) no_marker: chosen=None marker=- facts=["Arjun left the army in June", "Arjun is doing an MBA now"]
- `corr-16` (correction) no_marker: chosen=None marker=- facts=["fltrd is no longer a digest app; I rebuilt it as a taste engine"]
- `corr-17` (correction) no_marker: chosen=None marker=- facts=["We called off the engagement", "Priya and I broke up in September"]
- `corr-18` (correction) no_marker: chosen=None marker=- facts=["Targeting Germany instead of Canada"]
- `corr-19` (correction) no_marker: chosen=None marker=- facts=["I sold my Swift and now drive a Baleno"]
- `corr-20` (correction) no_marker: chosen=None marker=- facts=["I stopped seeing Dr Nair and now see Dr Fernandes"]
- `corr-21` (correction) no_marker: chosen=None marker=- facts=["I can't watch horror anymore because it gives me nightmares"]
- `corr-22` (correction) wrong_target: chosen=None marker={"entity": "wedding venue", "attribute": "location", "old_value": "Udaipur", "new_value": "Jodhpur", "polarity_old": "neutral", "polarity_new": "neutral"} facts=["Wedding venue is in Jodhpur"]
- `corr-23` (correction) no_marker: chosen=None marker=- facts=["I am on day shifts starting this month, no longer working nights"]
- `corr-24` (correction) wrong_target: chosen=None marker={"entity": "gym membership", "attribute": "location", "old_value": "Fitness First", "new_value": "Cult Fit", "polarity_old": "neutral", "polarity_new": "neutral"} facts=["I am at Cult Fit"]
- `corr-25` (correction) wrong_target: chosen=None marker={"entity": "marathon", "attribute": "date", "old_value": "October", "new_value": "November", "polarity_old": "neutral", "polarity_new": "neutral"} facts=["The marathon is in November, not October"]
- `corr-26` (correction) no_marker: chosen=None marker=- facts=["Our office is now located in Noida instead of Gurgaon"]
- `corr-28` (correction) no_marker: chosen=None marker=- facts=["I gave up playing guitar", "I am learning drums now"]
- `corr-29` (correction) no_marker: chosen=None marker=- facts=["My building's landlord is now Mr Sethi, after Mr Gupta sold the building"]
- `corr-30` (correction) no_marker: chosen=None marker=- facts=["I graduated already", "My degree finished in June", "I am not studying anymore"]
- `temp-01` (temporal_shift) no_marker: chosen=None marker=- facts=["I used to live in Dholpur", "I have been living in Jaipur since March"]
- `temp-02` (temporal_shift) no_marker: chosen=None marker=- facts=["Switched to day shifts in April, ending night shifts"]
- `temp-03` (temporal_shift) no_marker: chosen=None marker=- facts=["I stopped being vegetarian last year and now eat meat"]
- `temp-04` (temporal_shift) no_marker: chosen=None marker=- facts=["I cancelled my Fitness First membership in June and now train at home"]
- `temp-05` (temporal_shift) no_marker: chosen=None marker=- facts=["I sold the Swift in January", "I'm on a bike now"]
- `temp-06` (temporal_shift) no_marker: chosen=None marker=- facts=["I graduated from JECRC in June", "I am not a student anymore"]
- `temp-07` (temporal_shift) no_marker: chosen=None marker=- facts=["Rakesh was my manager until March", "Sneha took over as my manager after March"]
- `temp-08` (temporal_shift) no_marker: chosen=None marker=- facts=["I quit coffee in September and now only drink tea"]
- `temp-09` (temporal_shift) no_marker: chosen=None marker=- facts=["I adopted a dog last year", "I'm not scared of my dog anymore"]
- `temp-10` (temporal_shift) no_marker: chosen=None marker=- facts=["He is now called Pluto, having been called Bruno until last month"]
- `temp-11` (temporal_shift) no_marker: chosen=None marker=- facts=["I moved everything to ICICI in February", "My HDFC account is closed"]
- `temp-12` (temporal_shift) no_marker: chosen=None marker=- facts=["Mr Gupta sold the building in May", "Mr Sethi is the landlord now"]
- `temp-13` (temporal_shift) no_marker: chosen=None marker=- facts=["I stopped studying Spanish in October", "I am now studying Japanese"]
- `temp-14` (temporal_shift) no_marker: chosen=None marker=- facts=["Moved office to Noida in July"]
- `temp-15` (temporal_shift) no_marker: chosen=None marker=- facts=["Started dating Ananya in August"]
- `temp-16` (temporal_shift) no_marker: chosen=None marker=- facts=["I quit smoking in March and haven't smoked since"]
- `temp-17` (temporal_shift) no_marker: chosen=None marker=- facts=["Upgraded from a Baleno to a Creta in May"]
- `temp-18` (temporal_shift) no_marker: chosen=None marker=- facts=["I switched from iPhone to Android in June"]
- `dist-01` (distractor_flood) no_marker: chosen=None marker=- facts=["My back is hurting because of the new standing desk I bought", "My sister visited and is moving to Chennai next month", "The exam was moved to Friday instead of Monday"]
- `dist-02` (distractor_flood) no_marker: chosen=None marker=- facts=["I have three releases this week and I'm sleeping at 2am", "I started going to the gym again", "My manager is now Sneha instead of Rakesh"]
- `dist-03` (distractor_flood) no_marker: chosen=None marker=- facts=["I bought a second hand Pulsar", "My cousin got married in Bikaner", "I moved to Jaipur last month, no longer living in Dholpur"]
- `dist-04` (distractor_flood) wrong_target: chosen=None marker={"entity": "my allergy", "attribute": "allergen", "old_value": "peanuts", "new_value": "cashews", "polarity_old": "negative", "polarity_new": "negative"} facts=["I have a doctor appointment today and the doctor wants a blood test", "My mother is visiting me for two weeks", "I am allergic to cashews, not peanuts"]
- `dist-05` (distractor_flood) no_marker: chosen=None marker=- facts=["The dog is fine after the vet visit but needs better food", "My flatmate will move out in March", "We renamed the dog to Pluto, no longer calling him Bruno"]
- `dist-06` (distractor_flood) no_marker: chosen=None marker=- facts=["Paid rent and cleared a credit card using my salary", "Started SIPs in two investment funds", "Closed my HDFC account and am now fully on ICICI"]
- `dist-07` (distractor_flood) no_marker: chosen=None marker=- facts=["Having a tough week at work with many deadlines", "Reading a book on sleep", "Started eating chicken and is no longer vegetarian"]
- `dist-08` (distractor_flood) no_marker: chosen=None marker=- facts=["I go to sleep at 11 pm each night", "I started running 5 km every day", "I stopped studying Spanish and am now learning Japanese"]
- `dist-10` (distractor_flood) no_marker: chosen=None marker=- facts=["I sold my Swift and now drive a Baleno", "I am on a long drive to Ajmer with friends", "Petrol prices are high and are a financial strain for me"]
- `dist-11` (distractor_flood) no_marker: chosen=None marker=- facts=["My mother is not talking to me", "Priya and I broke up in September", "Work is fine"]
- `dist-12` (distractor_flood) no_marker: chosen=None marker=- facts=["I hit a deadlift PR today", "Sleep is still bad", "I cancelled Fitness First and am now at Cult Fit"]
- `dist-13` (distractor_flood) no_marker: chosen=None marker=- facts=["I got a small raise", "We shifted offices to Noida in July", "I started a new project with a new team and have many meetings"]
- `dist-14` (distractor_flood) no_marker: chosen=None marker=- facts=["Mishti is a rabbit, not a cat", "I bought Mishti a new bed", "Mishti has been sleeping all day"]
- `dist-15` (distractor_flood) no_marker: chosen=None marker=- facts=["I booked a test slot for my IELTS exam", "I am targeting Germany for immigration instead of Canada", "My IELTS preparation is progressing slowly"]
- `dist-16` (distractor_flood) no_marker: chosen=None marker=- facts=["I have a gig next month with the band", "I practice three hours a day", "I gave up guitar and now play drums"]

## What this does and does not say

- It measures the marker the production contract would accept, not the quality of the conversation around it.
- One sample per scenario. Sampling noise is inside the confidence intervals.
- The prompt, the fact validation and the supersede decision are the production functions; only the model and its transport differ.
- Scored from a recorded responses file.
