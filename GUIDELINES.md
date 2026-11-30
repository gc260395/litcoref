# Annotation guidelines (schema v0.2)

These guidelines define how characters, their mentions and their roles as
arguments of predicates are annotated in literary Japanese. They were developed
on Nakajima Atsushi's 『山月記』 and the opening of Mori Ōgai's 『舞姫』, which
supply most of the examples.

Version 0.2 covers **characters only**: people (and individuated animals) in the
story world, groups of them, the narrator and the generic person.

**Sources.** Predicate–argument rules follow the Kyoto University Text Corpus
guidelines for case, ellipsis and coreference tagging (京都大学テキストコーパス
「格・省略・共参照タグ付けの基準」), cited below as **K** with section or example
numbers. Mention and entity rules follow LitBank (Bamman, Lewke & Mansoor 2020),
OntoNotes, and Recasens, Hovy & Martí (2011) on near-identity.

## 1. Units of annotation

| unit | what it is | where it is recorded |
|---|---|---|
| entity | a character, a group of characters, or an exophoric referent | `entities` sheet → TEI `<listPerson>` |
| mention | an overt expression referring to an entity | `tokens` sheet → TEI `<rs>` |
| argument slot | the ガ / ヲ / ニ / ガ２ argument of a predicate, overt or omitted | `predicates` sheet → TEI `<link>` in `<standOff>` |
| quotation | direct speech, with speaker and addressee | `tokens` + `quotes` sheets → TEI `<said>` |

Tokens, base phrases, dependencies and the list of predicates come from KWJA
and are not edited (see §4.6).

## 2. Entities

**2.1 Ids.** Each entity has a short ASCII id (`richo`, `ensan`), a label as it
appears in the text, and a kind: `character`, `group`, `exophora` or `place`.

**2.2 Notes.** The note column gives, in Japanese, what a reader needs to
identify the character (李徴：虎になった後も同一人物). The notes are also given to
the language models in the evaluation, so they describe the character and
never the annotation of particular sentences.

**2.3 Exophoric entities.** Two entities are predefined and are used **only in
argument slots, never for overt mentions**:

- `narrator`: the extradiegetic narrator, as the source of narratorial
  evaluation (§4.4). In a first-person narrative whose narrator is a character
  (『舞姫』), that character's own entity is used instead.
- `unspec_person`: the generic or unspecified person (人は…), the counterpart of
  K's 不特定:人.

Linking overt generic noun phrases to `unspec_person` would chain all of them
into a single entity; the converter warns when this happens.

**2.4 Groups.** A group made of defined characters is an entity of kind `group`
whose `members` lists their ids (`oota_erisu`: `oota-toyotarou,erisu`), corresponding to
K's SE sets (K 5.2). A group whose members are not individually defined (供廻り)
is a `group` without members.

## 3. Mentions

**3.1 Specific referents only.** A noun phrase is a mention if it refers to a
particular person or group in the story world, named or not: 駅吏, 供廻り, 妻子,
同輩, 留学生の一群れ, 質屋の使い. Generic, non-specific,
hypothetical or negated noun phrases are not mentions: 旅人 in the station
official's warning, 長安風流人士 (a class, in a dream), 詩友 (under negation),
俗物, 友人 in 友人の少かった李徴. As in LitBank and OntoNotes, generics are never
linked to each other or to specific individuals.

**3.2 Predicative nouns are not mentions:** 人間だった, 虎と成り果てた, 虎に近づいて
行く (a class reading). The copula's ガ is annotated, the predicate noun is not
(K 3.7). Exception: an identity statement with a name (おれは李徴だ) is a
mention, since LitBank links identity copulas asserted as true.

**3.3 Spans are maximal**, with entity, type and subtype on the first token:
その連中, かの人々, 陳郡の袁傪という者 are single mentions. A mention containing
the character's proper name has type `name`. Mentions do not nest.

**3.4 Types and subtypes.**

| form | type | subtype |
|---|---|---|
| proper name, or a phrase containing it | name | — |
| 己 (おれ), 余, 私 | pron | 1st |
| 自分 as the speaker's self-reference (自分の中の人間) | pron | 1st |
| 自分, 自ら bound by a subject in the same clause (≈ 彼自身) | pron | refl |
| わが, 我が, 吾が | pron | 1st (possessives are pronoun mentions, as in LitBank) |
| 君, お前, 汝 | pron | 2nd |
| 彼, 彼女 | pron | 3rd |
| これ, それ, あれ, こいつ referring to a person | pron | dem |
| この, その, かの + noun (その連中) | np | dem |
| other noun phrases (駅吏, 少女) | np | — |

- その alone as a possessor (その目) is not a mention: the character is recorded
  as the ノ-argument of the noun (`no_arg` on 目). K does not tag adnominal
  この／その／あの; it tags the noun.
- 皆 / みな is a mention only when it heads a phrase referring to an established
  group; adverbial みな is not.

**3.5 One entity across transformation.** The tiger in 『山月記』 is `richo`, with
feature `transformed`; 自分の中の人間 is `richo` with feature `human`.
Coreference is discourse-based, not metaphysical (LitBank); this is a case of
near-identity (Recasens et al. 2011), handled by keeping one entity and marking
the facet.

**3.6 Metonymy (声, 口).** A body part or voice is a mention of the character,
with feature `metonymy`, only when it is the agent of a speech act (声が言う,
声は答えた); the character then fills the slot (声が言った → ガ `richo`). Elsewhere
it is not a mention: its owner is recorded as `no_arg` (叢中の声 → `richo`), and
a slot filled by the voice itself stays empty (声が響いた; 声に随って → ニ empty).

**3.7 Animals** are annotated only when they are individuated participants;
獣ども as a class is not.

## 4. Argument slots

**4.1 Cases.** Four slots are annotated for every predicate: ガ, ヲ, ニ and ガ２.
They are the **surface cases of the predicate as written**, voice included:
in 李徴は江南尉に補せられた the ガ of 補せられた is 李徴. A slot is filled only when
a character fills it; whether the argument is overt or omitted is computed
afterwards from the dependencies (README, *How categories are computed*).

**4.2 Groups as arguments.** A slot with several referents takes the group
entity (K's [and] mode, K 3.7.5): これを上りて → ガ `oota_erisu`. Only the
referent the text makes the argument is annotated: 袁傪は…出発した → ガ `ensan`,
not the escort.

**4.3 Experiencers and possessors** (K 3.4.1, 3.7.2–3.7.3).

| predicate | rule | example |
|---|---|---|
| perception and evidentials: 見える, 聞こえる, 思われる | perceiver = ニ | 虎は…躍りかかるかと見えた → ニ `ensan` |
| ability and understanding: 出来る, わかる, 〜難い | overt に → ニ; overt は/が → ガ２; omitted → ニ | 己には…出来ない → ニ `richo`; 分らぬ。→ ニ `unspec_person` |
| possession: ある | possessor = ガ２ (K ex. 45) | その声に袁傪は聞き憶えがあった → ガ２ `ensan` |
| idioms *N* が *V*: 気が付く, 気がする | person = ガ２ (the outer ガ, K 3.4.1) | 己は漸くそれに気が付いた → ガ２ `richo` |

In narration, the perceiver is the focalizing character when the passage is
clearly focalized through them, otherwise `narrator`.

**4.4 Narratorial evaluation** verbs outside any entity's
perception have `narrator` as its ガ or ニ, the literary counterpart of K's 著者
(K ex. 105–108).

**4.5 Copulas and adjectives are predicates** (K 3.1, ex. 11: 太郎はまだ学生だ →
ガ 太郎). Adjectives and adjectival nouns are annotated in predicative use;
adverbial uses (よく, 丁寧に) stay empty.

**4.6 The predicate list is KWJA's.**
- Every predicate KWJA detects is annotated; items KWJA marks as predicates but
  which are not (adverbs, nouns) keep all slots empty.
- Where KWJA splits off an auxiliary (やしけん, 戴ける), the main verb's row is
  annotated and the auxiliary's row stays empty.
- A predicate KWJA missed is added by hand only when a character fills one of
  its slots.

**4.7 Not annotated in v0.2.** ト (reciprocal and comitative partners: 別れる,
対談する, 話を交わす, 親しい get only their ガ); arguments that are not characters;
nested mentions.

## 5. Quotations

Direct speech is recorded with its speaker (`who`) and, where clear, its
addressee (`toWhom`). Quotations are first detected from 「」 and then corrected
by hand:
- speech presented without 「」 (李徴's long monologue) is marked as a
  quotation;
- material in 「」 that is not speech (a term or a title: 「レエベマン」) is not.

Inside a quotation, first- and second-person reference is resolved relative to
the speaker and the addressee.

## 6. Notes for evaluation

- Because the predicate list is KWJA's (§4.6), predicates KWJA misses cannot be
  scored; results are reported as given KWJA's predicate detection.
- ガ２ is annotated but was not scored in the pilot evaluation, which covers
  ガ, ヲ and ニ.

## References

Bamman, D., Lewke, O., & Mansoor, A. (2020). An annotated dataset of coreference
in English literature. *Proceedings of LREC 2020*, 44–54.

Recasens, M., Hovy, E., & Martí, M. A. (2011). Identity, non-identity, and
near-identity: Addressing the complexity of coreference. *Lingua*, 121(6),
1138–1152.

Weischedel, R., Pradhan, S., Ramshaw, L., Palmer, M., Xue, N., Marcus, M., ... & Houston, A. (2011). Ontonotes release 4.0. LDC2011T03, Philadelphia, Penn.: Linguistic Data Consortium, 17.