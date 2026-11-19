/** Tipos del "Tablero de control de rutas" (GET /routes/board y panel del día). */

export interface BoardRep {
  userId: number;
  name: string;
  zoneId: number | null;
  zoneName: string | null;
  managerId: number | null;
  managerName: string | null;
  role: string;
  isActive: boolean;
}

export interface BoardDay {
  routeDayId: number;
  routeId: number;
  routeName: string;
  routeType: "regular" | "campaign";
  /** "YYYY-MM-DD" */
  workDate: string;
  userId: number;
  /** Dueño de la ruta. Si no es `userId`, el día está a nombre de otro trade. */
  ownerUserId: number | null;
  ownerName: string | null;
  /** Día PRESTADO desde el tablero: cuenta (visitas y los 5 KPIs) para `userId`, no para el dueño. */
  lent: boolean;
  /** Prestado a un trade fuera de la jerarquía del que mira: se muestra en la fila del dueño, solo lectura. */
  lentOut?: boolean;
  /** Fila del tablero donde va el día (`userId`, o el dueño de la ruta si `lentOut`). */
  rowUserId?: number | null;
  /** Nombre de `userId`; "otro equipo" si está fuera de la jerarquía del que mira. */
  userName?: string | null;
  status: string;
  pdvCount: number;
  doneCount: number;
  hasVisits: boolean;
  /** No se puede mover ni borrar: con visitas, empezado o de una fecha pasada. */
  locked: boolean;
}

export interface BoardRoute {
  routeId: number;
  name: string;
  routeType: "regular" | "campaign";
  assignedUserId: number | null;
  zoneId: number | null;
  frequencyType: string | null;
  frequencyConfig: string | null;
  endDate: string | null;
  /** null en rutas no vigentes que solo aparecen por tener días en el rango. */
  pdvCount: number | null;
  isLive: boolean;
}

export interface RouteBoardData {
  dateFrom: string;
  dateTo: string;
  /** Hoy en Argentina según el servidor. */
  today: string;
  reps: BoardRep[];
  days: BoardDay[];
  routes: BoardRoute[];
}

export interface BoardDayPdv {
  pdvId: number;
  name: string;
  address: string | null;
  city: string | null;
  plannedOrder: number;
  executionStatus: string;
  hasVisit: boolean;
}

export interface BoardDayDetail {
  routeDayId: number;
  routeId: number;
  routeName: string;
  routeType: "regular" | "campaign";
  frequencyType: string | null;
  frequencyConfig: string | null;
  endDate: string | null;
  workDate: string;
  userId: number;
  userName: string | null;
  /** Dueño de la ruta cuando no es el trade del día (día a nombre de otro). */
  ownerUserId: number | null;
  ownerName: string | null;
  lent: boolean;
  status: string;
  hasVisits: boolean;
  locked: boolean;
  pdvs: BoardDayPdv[];
}

export interface BoardPdvCandidate {
  pdvId: number;
  name: string;
  address: string | null;
  city: string | null;
  inRoute: boolean;
}

export interface ShiftWeekdayResult {
  routeId: number;
  frequencyType: string;
  frequencyConfig: string;
  assignedUserId: number | null;
  /** Días corridos al nuevo día de la semana. */
  moved: number;
  /** Días eliminados (pasaban la fecha de fin o chocaban con otro día de la ruta). */
  removed: number;
  /** Días que no se tocaron (con visitas o ya empezados). */
  kept: number;
}
