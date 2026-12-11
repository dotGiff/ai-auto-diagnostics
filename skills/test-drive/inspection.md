# Inspection photo walkthrough (test-drive §5 step 4)

The checks a scan can't do (fluids, leaks, tyres, brakes, body, rust, underside), one photo at a time.
**You read the photo. The command only records what you decided.** It never judges a photo, and a step nobody
answered never counts as a pass. Arguments: `autodiag inspection --help`.

## 0. Before the first photo
- Send `autodiag brief inspection` (flashlight, paper towel, phone; car level and engine off).
- `autodiag inspection plan` prints the ordered steps: engine bay, outside, underneath, inside. This model's known
  weak spots come first in their zone. Only model issues with a valid inspect block get a step; a "not planned"
  line lists the rest with why. Fix each issue's inspect block in the scorecard (or mark it not visual) and plan
  again. Answers are kept across re-plans.
- Tell the owner: "About 15 to 18 photos. Send each one here. Say skip for any you can't do."

## 1. Each step
1. `autodiag inspection next`. Send the owner its **Ask** line in your own short words. Keep **Look for** to
   yourself; it's your yardstick.
2. The owner sends the photo. Save it to a scratch folder and read it.
3. Decide against **Look for**:
   - pass: you can see the area clearly and it's fine.
   - concern: something to price or ask about (damp seal, uneven tread, low coolant).
   - fail: clear damage (milky oil, dripping fluid, rust-through, cords showing).
   - not checked: too dark, blurry, too far, the wrong part, or you can't tell. **Never guess a pass from a poor
     photo.** Ask once for a retake (flashlight, closer, from below); if the second is no better, record not checked
     with the reason.
4. Record it with `autodiag inspection record`: the step, the result, one short line of reason saying what the
   photo shows, and the photo. It copies the photo with its location and camera data removed and updates the
   scorecard check: fail if any step failed, warn on a concern, pending while any step is not checked, pass only
   when every step passed. Partial steps (brake rotor, dash lights, weak spots) never pass a check on their own.
   Photos only make a check worse, or move it from pending to pass.
5. Tell the owner the result in one line, then the next ask.

- **The owner looked but can't send a photo:** record it as their word (by eye). Only for a clear answer ("tyres
  say 2223, tread looks even"); anything vague is not checked.
- **Retake or second look:** a worse answer just records. A milder one is refused unless you give the reason it
  supersedes the first ("first photo too dark"), and a photo-backed concern or fail can only be superseded with a
  new photo. The old answer stays in the history.
- **Skip:** record not checked, reason "skipped". It stays not checked in the scorecard, the report and the offer
  sheet.
- A photo shows a problem in another step's area (oil drips seen in the tyre photo)? Record the step you asked for,
  and mention the other when you reach it.
- Hot engine: coolant from the overflow tank only. Never open a radiator cap. Underneath: only what they can see
  crouching or lying beside the car; nobody under a car on a jack.

## 2. After the last step
- `autodiag inspection status`. Tell the owner the concerns and fails, then "Not checked: …" in one line.
- Fails and concerns need repair prices in car-grade.
- Overruling a photo (the mechanic found it dry on the lift): `autodiag scorecard set` on that check with the reason
  it supersedes the photo. Without a reason it's refused; the reason stays on the check and in the report.
- Then the items photos can't cover, with `autodiag scorecard set`: shifts, steering and suspension, brakes,
  electrics and A/C, the listing's claims.
