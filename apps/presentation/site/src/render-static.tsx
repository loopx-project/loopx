import { renderToString } from "react-dom/server";
import { App } from "./App";
import { LhtbBrief } from "./LhtbBrief";
import { SweMarathonBrief } from "./SweMarathonBrief";
import TimeMachine from "./time-machine/TimeMachine";
import DelegationLab from "./delegation-lab/DelegationLab";
import type { Language, PublicPage } from "./page-metadata";
import { InitialLanguageContext } from "./usePublicPageNavigation";

export function render(page: PublicPage, language: Language = "en") {
  const view = page === "delegationLab" ? <DelegationLab /> : page === "timeMachine" ? <TimeMachine /> : page === "home" ? <App /> : page === "lhtb" ? <LhtbBrief /> : <SweMarathonBrief />;
  return renderToString(<InitialLanguageContext.Provider value={language}>{view}</InitialLanguageContext.Provider>);
}
