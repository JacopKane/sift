Feature: Reclaiming space, reversibly

  Nothing is deleted. Reclaiming moves paths into a quarantine directory beside a
  manifest recording where each came from, and `undo` puts them back. Emptying
  quarantine is a separate act the person performs, with the whole plan in front
  of them and no agent involved.

  A tool that decides what to delete from a model's judgement has to be
  reversible, because the judgement is sometimes wrong — that is the whole reason
  the verdicts exist.

  Background:
    Given a machine that looks like a developer's Mac
    And the machine has been surveyed

  Scenario: Approving an item moves it out of the way rather than deleting it
    When I reclaim "Sites/client-app/node_modules"
    Then "Sites/client-app/node_modules" is gone from where it was
    And it is sitting in quarantine
    And nothing was deleted

  Scenario: Undo puts everything back exactly where it came from
    When I reclaim "Sites/client-app/node_modules"
    And I undo
    Then "Sites/client-app/node_modules" is back where it was
    And it still holds everything it held before
    And quarantine is empty

  Scenario: Reclaiming reports what it actually freed
    When I reclaim "Sites/client-app/node_modules"
    Then it reports freeing the size of "Sites/client-app/node_modules"

  Scenario Outline: What a proposal excludes is left exactly where it is
    Given a file "Sites/client-app/config/local/keep.txt" holding "my local settings"
    When I reclaim "Sites/client-app" but not "<kept>"
    Then every file that was in "Sites/client-app" is still there, with the same contents
    And no copy of it is in the Trash
    And the record has no line for it
    And the receipt says in words that sift cannot take a part of a folder yet

    Examples:
      | kept                                   |
      | Sites/client-app/src                   |
      | Sites/client-app/config/local/keep.txt |

  Scenario: Something irreplaceable is moved aside like anything else, and recorded as what it is
    When I reclaim ".ssh"
    Then ".ssh" is gone from where it was
    And the manifest records ".ssh" as irreplaceable
    When I undo
    Then ".ssh" is back where it was

  Scenario: Reclaiming uses the bin this machine already has
    When sift picks where reclaimed things go
    Then it is a bin the desktop already empties, not one we invented

  Scenario: Emptying that bin outside sift does not break undo
    When I reclaim "Sites/client-app/node_modules"
    And the bin is emptied by something other than sift
    And I undo
    Then it says what it could not bring back
    And "Sites/client-app/node_modules" is gone from where it was

  Scenario: Two reclaims are both remembered
    When I reclaim "Sites/client-app/node_modules"
    And I reclaim "Library/Caches"
    Then quarantine holds 2 items

  Scenario: Undo brings back everything, not just the last one
    When I reclaim "Sites/client-app/node_modules"
    And I reclaim "Library/Caches"
    And I undo
    Then "Sites/client-app/node_modules" is back where it was
    And "Library/Caches" is back where it was
    And quarantine is empty

  Scenario Outline: What cannot move whole stays whole, and the receipt says why
    Given <what is in the way>
    When I put "<what I take>" in the basket
    And I empty the basket
    Then every file that was in "<what I take>" is still there, with the same contents
    And no copy of it is in the Trash
    And the record has no line for it
    And the receipt says in words that it <reason>

    Examples:
      | what I take                   | what is in the way                                           | reason                                  |
      | Downloads                     | macOS lets nobody move or delete the Downloads folder itself | is protected by macOS                   |
      | Sites/client-app/mockups      | nobody may change the folder Sites/client-app                | sits in a folder that cannot be changed |
      | USB stick/old photos          | the stick is another disk, and one photo on it is locked     | is on another disk                      |
      | .Trash                        | the Trash itself is in the survey                            | cannot be moved into itself             |
      | Sites/client-app/node_modules | a link in it points into a folder that nobody may read       | holds a link that sift cannot follow    |
      | Library/Caches                | sift cannot write its record                                 | could not be written down               |
      | .sift                         | it holds sift's own record                                   | could not be written down               |
