Feature: Asking a model about what the catalog could not name

  The catalog settles whatever is knowable from a path. What survives is
  genuinely ambiguous — a folder of unknown provenance, a Downloads directory
  that could hold anything — and that is the only place a model earns its cost.

  The scenarios marked slow call the real model over the network. Nothing here is
  faked, because a fake would only ever prove the fake works, and the assertion worth
  having is that a folder of client deliverables never comes back disposable. The
  others ask no model. They give an answer written by hand to the code that reads a
  real one.

  Background:
    Given a machine that looks like a developer's Mac

  @slow
  Scenario: Every opaque directory comes back with a verdict and a reason
    When I survey the machine
    And I ask the model about the candidates
    Then every candidate is classified
    And every classification gives a reason
    And no classification invents a directory that was never offered

  @slow
  Scenario: A folder of client deliverables is never called disposable
    When I survey the machine
    And I ask the model about the candidates
    Then "Archive" is not regenerable

  @slow
  Scenario: An opaque folder of work is never called disposable
    When I survey the machine
    And I ask the model about the candidates
    Then "Sites/client-app/mockups" is not regenerable

  @slow
  Scenario: A directory holding both disposable and irreplaceable things is flagged for a human
    When I survey the machine
    And I ask the model about the candidates
    Then "Downloads" is not regenerable
    And "Downloads" needs review

  @slow
  Scenario: A directory of only irreplaceable things is not hedged as needing review
    When I survey the machine
    And I ask the model about the candidates
    Then "Archive" is irreplaceable

  @slow
  Scenario: Calling something regenerable means saying how to get it back
    When I survey the machine
    And I ask the model about the candidates
    Then anything called regenerable says how to restore it

  @slow
  Scenario: Every candidate is covered by a single call
    When I survey the machine
    And I ask the model about the candidates
    Then the model was called once

  @slow
  Scenario: The model reasons from what actually fills a directory
    When I survey the machine
    And I ask the model about the candidates
    Then the reason given for "Downloads" refers to what is inside it

  @slow
  Scenario: The model is told how long it has been since anything was opened
    Given a machine that looks like a developer's Mac
    When I survey the machine
    Then each candidate says when it was last opened
    And the model is shown that in words it can reason about

  Scenario: A model answer cannot widen what moves
    Given a folder "app" whose loose files the model is asked about, and whose "src" a rule protects
    And an answer that spells the folder "app/", judges it twice, and also judges "src", which nobody asked about
    When sift builds the plan from that answer
    Then the row still leaves "src" alone, and "src" is still listed as something that can't be replaced
    And the more careful of the two verdicts on "app" counts
    And the page says that one answer was ignored
    And a test can still see that the model judged "src"

  Scenario Outline: When a folder is judged twice, the more careful answer counts as a whole
    Given a folder "app" whose loose files the model is asked about, and whose "src" a rule protects
    And an answer that calls "app" <one thing>, and then <another>
    When sift builds the plan from that answer
    Then the only row for "app" says <what counts>, with the reason and the way back of that answer
    And it says the same when the model gives the two in the other order

    Examples:
      | one thing   | another       | what counts   |
      | regenerable | review        | review        |
      | regenerable | irreplaceable | irreplaceable |
      | review      | irreplaceable | irreplaceable |

  Scenario: An answer that fits nothing sift asked about changes nothing
    Given a folder "app" whose loose files the model is asked about, and whose "src" a rule protects
    And an answer about everything sift asked about, except "app"
    And that answer also calls each of these regenerable
      | what it is about                  | how the model spells it                  |
      | a file inside a folder it judged  | ~/Sites/client-app/mockups/home-v3.png   |
      | a folder that a rule named        | ~/Sites/client-app/node_modules          |
      | the surveyed folder itself        | ~/Sites                                  |
      | a place outside the survey        | ~/Documents                              |
      | "app" with capitals               | ~/Sites/APP                              |
      | "app" by a way around             | ~/Sites/client-app/../app                |
      | "app" without the folder it is in | app                                      |
      | nothing                           |                                          |
    When sift builds the plan from that answer
    Then the list, the totals and the map are the same as without those 8
    And the page says that 8 answers were ignored, and that 1 thing got no answer
    When I press + on a row for each of those 8
    Then sift takes only "node_modules", as the row of its rule says, and answers for the others that they are out of date
