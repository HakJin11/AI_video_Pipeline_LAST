from render import render,PLACES
import concurrent.futures

B=('One uninterrupted medium shot of the black-shirt man walking slowly toward screen left. '
   'He speaks the entire supplied recording: the initial weary exclamation, the brief recorded pause, then the full conversational question. '
   'Each spoken phrase has continuously changing natural lip and jaw articulation timed to the recording; the lips rest during the recorded pause. '
   'His expression is mildly unimpressed but relaxed, both eyes and the mouth remain visible at the original three-quarter angle. '
   'Gentle shoulder sway and arm swing, short even steps. The camera tracks alongside at the same slow pace, keeping the original subject size and position. '
   'Same person, clothes, empty open location and lighting, natural background parallax, one continuous take.')
C=('One uninterrupted medium shot of the striped-shirt man. He clearly speaks every word in the supplied recording with natural changing vowel and consonant mouth shapes, following its exact rhythm. '
   'His jaw and lips keep articulating until the last audible syllable, then relax. He keeps looking toward the conversation just outside screen left, with both eyes and the entire mouth visible. '
   'He walks slowly toward screen left with a small natural arm swing and subtle shoulder sway. The camera follows at his pace with constant framing. '
   'Preserve the exact face, tousled brown hair, striped shirt and open setting in the first frame. Real location lighting, coherent background parallax, one person only.')
A=('One continuous medium tracking shot of the woman walking slowly left. She says the supplied short request aloud with clear lip and jaw articulation synchronized to the recording. '
   'Her face stays at the same readable three-quarter angle. She makes one small final step with natural arm and shoulder motion while speaking. '
   'After the last word, she gently slows to a relaxed standing posture; the camera slows together with her. '
   'The remaining time shows small natural breathing and blinking, with lips at rest. Same woman, clothes, camera side and location throughout.')

def task(place,label):
    prompt={'B23':B,'C6':C,'A8stop':A}[label]
    prompt+=' Location: '+PLACES[place]['en']+'.'
    return render(place,label,version='v2',seed={'B23':33806045047503,'C6':21468734056644,'A8stop':486112440}[label],
                  prompt_override=prompt,stop_strength=.35,end_strength=.45)

if __name__=='__main__':
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        tasks=[pool.submit(task,place,label) for label in ['B23','C6','A8stop'] for place in PLACES]
        for task in concurrent.futures.as_completed(tasks):task.result()
