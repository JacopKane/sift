Feature: The page in the browser

  As a person who looks after sift, I want a pretend Mac to run it on, so that
  real clicks test the page and no picture ever shows my own files.

  @browser
  Scenario: From the first screen to a plan, without a key
    Given the demo machine has Downloads and Desktop but no Pictures, and there is no model key
    When I open sift
    Then "Where should I look?" offers Downloads and Desktop, and not Pictures
    When I pick Downloads, which holds the project "old-site"
    Then the row "node_modules" says "rebuilds itself", its size, its age and "npm install"
    And the page says how many things went unjudged, and why
    When I press Shift+Tab from "Try again" beside that message
    Then the keys are on the message, which sift names "Message from sift"
    When I press "Try again" beside that message
    Then sift surveys Downloads again, and does not run Undo

  @browser
  Scenario: "Try again" beside what Undo said runs Undo again, and does not survey
    Given the demo machine has Downloads and Desktop but no Pictures, and there is no model key
    When I open sift
    And I pick Downloads, which holds the project "old-site"
    And I put "node_modules" in the Trash panel and empty it
    Then the row "node_modules" is no longer in the list, and every folder it stood for is in the Trash
    When something new stands where that "node_modules" was
    And I press Undo
    Then the page says that "node_modules" stayed in the Trash, because something is in its place
    When I move the new one aside, and press "Try again" beside that reason
    Then that "node_modules" is back where it was, and the page did not survey again

  @browser
  Scenario: Undo stops the count, and Undo and Empty do nothing while one of them runs
    Given the demo machine has Downloads and Desktop but no Pictures, and there is no model key
    When I open sift
    And I pick Downloads, which holds the project "old-site"
    And I put "node_modules" in the Trash panel and press Empty
    And another sift holds the record, and I press Undo during the count
    Then the count stops, and Undo and Empty are off
    And pressing Undo or Empty again sends nothing
    When the other sift lets go
    Then Undo answers, and "node_modules" stays in the Trash panel and in its place

  @browser
  Scenario: Undo, Empty and "Try again" do nothing while an emptying runs
    Given the demo machine has Downloads and Desktop but no Pictures, and there is no model key
    When I open sift
    And I pick Downloads, which holds the project "old-site"
    Then the page says how many things went unjudged, and why
    When I put "node_modules" in the Trash panel and press Empty
    And another sift holds the record until the count is over
    Then the emptying waits, and Undo, Empty and "Try again" beside that message are off
    And pressing Undo, Empty or "Try again" meanwhile sends nothing
    When the other sift lets go
    Then the emptying answers, and every "node_modules" of the row is in the Trash with no Undo sent

  @browser
  Scenario: "Try again" beside what Undo said does nothing while an Undo runs
    Given the demo machine has Downloads and Desktop but no Pictures, and there is no model key
    When I open sift
    And I pick Downloads, which holds the project "old-site"
    And I put "node_modules" in the Trash panel and empty it
    And something new stands where that "node_modules" was
    And I press Undo
    Then the page says that "node_modules" stayed in the Trash, because something is in its place
    When another sift holds the record, and I press "Try again" beside that reason
    Then "Try again" is off, and pressing it again sends nothing
    When the other sift lets go
    Then Undo answers once, and the page still says why "node_modules" stayed in the Trash

  @browser
  Scenario Outline: Another website cannot start a survey, and the same address typed in still does
    Given the demo machine has Downloads and Desktop but no Pictures, and there is no model key
    And sift runs on it, and another website has a link to sift with Downloads in it
    When I open that website, and <how I get to sift>
    Then I am on sift's first screen, and its address names no folder
    And sift was never asked to survey
    When I type the same address myself
    Then sift surveys Downloads at once
    And the row "node_modules" says "rebuilds itself", its size, its age and "npm install"

    Examples:
      | how I get to sift                   |
      | I click the link                    |
      | the website sends the tab by itself |

  @browser
  Scenario Outline: The recorder stops before the first click when something is not pretend
    Given a recording on the demo machine, but <what is wrong>
    When I start the recorder
    Then it stops before the first click, and says <what I read>
    And nothing moved and no picture was saved

    Examples:
      | what is wrong                       | what I read                      |
      | the Trash is outside the demo home  | where the Trash is               |
      | the record is outside the demo home | where the record is              |
      | the page shows the real user's name | which words on the page it found |
      | the home is not a demo home         | which folder it refused          |

  Scenario: The page sift serves is built from the page source in this repo
    Given the page source and the built page in this repo
    Then the built page carries the fingerprint of that source
    When one word changes in a copy of the source
    Then this check fails on the copy, and says to build the page again
